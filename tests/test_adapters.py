"""Tests for Claude Code, Cursor, Pi, Codex/Gemini, OpenAPI adapters and compat-bridge."""

from __future__ import annotations

import json
from pathlib import Path

from minisweagent.harness.adapters import AdapterRegistry
from minisweagent.harness.extensions import ExtensionRuntime
from minisweagent.harness.mcp.config import load_mcp_configs
from minisweagent.harness.skills import SkillManager
from minisweagent.harness.tools import ToolPermission, ToolRegistry
from minisweagent.models.test_models import DeterministicToolcallModel, make_toolcall_output
from volt import create_session

from volt_extensions import COMPAT_BRIDGE_EXTENSION
from volt_extensions.adapters.codex_gemini import _parse_simple_toml
from volt_extensions.compat_bridge import CompatRuleProvider


def test_adapter_entrypoint_discovery() -> None:
    reg = AdapterRegistry()
    diags = reg.discover_entry_points()
    assert not diags
    eco_names = {a.name for a in reg.list_ecosystem_adapters()}
    assert {"agentskills", "mcp-json", "claude-code", "cursor", "pi-mono", "codex-gemini", "openapi"} <= eco_names


def test_claude_code_adapter_full_conversion_and_materialization(tmp_path: Path) -> None:
    src = tmp_path / "claude_repo"
    (src / ".claude" / "skills" / "triage").mkdir(parents=True)
    (src / ".claude" / "commands").mkdir(parents=True)
    (src / ".claude" / "agents").mkdir(parents=True)

    (src / "CLAUDE.md").write_text("Always run pytest after edits.\n", encoding="utf-8")
    (src / ".claude" / "skills" / "triage" / "SKILL.md").write_text(
        "---\nname: triage\ndescription: Triage failing CI jobs\n---\n\nInspect logs carefully.\n",
        encoding="utf-8",
    )
    (src / ".claude" / "commands" / "review.md").write_text(
        "---\ndescription: Review recent git diff\nallowed-tools: [read_file, bash]\n---\n\nCheck edge cases.\n",
        encoding="utf-8",
    )
    (src / ".claude" / "agents" / "auditor.md").write_text(
        "---\ndescription: Read-only security auditor\ntools: read_file, grep\nmodel: opus\n---\n\nScan auth boundaries.\n",
        encoding="utf-8",
    )
    (src / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"docs": {"url": "https://docs.example.com/mcp"}}}),
        encoding="utf-8",
    )
    (src / ".claude" / "settings.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": []}]}}),
        encoding="utf-8",
    )

    reg = AdapterRegistry()
    reg.discover_entry_points()
    bundle = reg.convert(src)
    assert {"triage", "cmd-review", "agent-auditor"} <= {s.name for s in bundle.skills}
    assert [r.name for r in bundle.rules] == ["claude-project-instructions"]
    assert [m.name for m in bundle.mcp_servers] == ["docs"]
    assert any(d.code == "claude_hooks_migration" for d in bundle.diagnostics)

    dest = tmp_path / "volt_dest"
    reg.materialize(bundle, dest)
    mgr = SkillManager()
    mgr.discover_directory(dest / ".volt" / "skills", scope="project")
    assert {"triage", "cmd-review", "agent-auditor", "claude-project-instructions"} <= set(mgr.skills)
    loaded_mcp, mcp_diags = load_mcp_configs(project_file=dest / ".volt" / "mcp.json", project_trusted=True)
    assert not mcp_diags
    assert [m.name for m in loaded_mcp] == ["docs"]


def test_cursor_adapter_converts_mdc_cursorrules_and_mcp(tmp_path: Path) -> None:
    src = tmp_path / "cursor_repo"
    (src / ".cursor" / "rules").mkdir(parents=True)
    (src / ".cursor" / "rules" / "python.mdc").write_text(
        "---\ndescription: Python typing standard\nglobs: '*.py, tests/*.py'\nalwaysApply: false\n---\n\nUse list[...] hints.\n",
        encoding="utf-8",
    )
    (src / ".cursor" / "rules" / "always.mdc").write_text(
        "---\nalwaysApply: true\n---\n\nKeep diffs minimal.\n",
        encoding="utf-8",
    )
    (src / ".cursorrules").write_text("Prefer pytest over unittest.\n", encoding="utf-8")
    (src / ".cursor" / "mcp.json").write_text(
        json.dumps({"mcpServers": {"local_helper": {"command": "python3", "args": ["-m", "helper"]}}}),
        encoding="utf-8",
    )

    reg = AdapterRegistry()
    reg.discover_entry_points()
    bundle = reg.convert(src)
    by_name = {r.name: r for r in bundle.rules}
    assert {"cursor-python", "cursor-always", "cursor-rules"} <= set(by_name)
    assert by_name["cursor-python"].globs == ["*.py", "tests/*.py"]
    assert by_name["cursor-always"].always_apply is True
    assert [m.name for m in bundle.mcp_servers] == ["local_helper"]


def test_pi_mono_adapter_converts_package_and_activates_stub(tmp_path: Path) -> None:
    src = tmp_path / "pi_pkg"
    (src / ".pi" / "skills" / "pi-helper").mkdir(parents=True)
    (src / ".pi" / "prompts").mkdir(parents=True)
    (src / ".pi" / "extensions").mkdir(parents=True)
    (src / "package.json").write_text(
        json.dumps({"name": "demo-pi", "pi": {"skills": ["./.pi/skills"], "prompts": ["./.pi/prompts"], "extensions": ["./.pi/extensions/sample.ts"]}}),
        encoding="utf-8",
    )
    (src / ".pi" / "skills" / "pi-helper" / "SKILL.md").write_text(
        "---\nname: pi-helper\ndescription: Helper imported from Pi\n---\n\nStay minimal.\n",
        encoding="utf-8",
    )
    (src / ".pi" / "prompts" / "check.md").write_text("Run focused checks.", encoding="utf-8")
    (src / ".pi" / "extensions" / "sample.ts").write_text("export default function() {}\n", encoding="utf-8")

    reg = AdapterRegistry()
    reg.discover_entry_points()
    bundle = reg.convert(src)
    assert {"pi-helper", "prompt-check"} <= {s.name for s in bundle.skills}
    assert [e.name for e in bundle.extensions] == ["pi-sample"]
    assert any(d.code == "pi_ts_extension_stub" for d in bundle.diagnostics)

    dest = tmp_path / "volt_dest"
    reg.materialize(bundle, dest)
    ext_rt = ExtensionRuntime()
    loaded = ext_rt.load_from_path(dest / ".volt" / "extensions" / "pi-sample", scope="project")
    assert loaded is not None
    assert ext_rt.activate_all() == ["pi-sample"]


def test_codex_gemini_adapter_and_python310_toml_fallback(tmp_path: Path) -> None:
    toml_text = (
        '[mcp_servers.docs]\n'
        'command = "npx"\n'
        'args = ["-y", "docs-mcp"]\n'
        '[mcp_servers.docs.env]\n'
        'DOCS_TOKEN = "${DOCS_TOKEN}"\n'
        'API_KEY = "sk-proj-1234567890abcdefghijklmnop"\n'
    )
    parsed_fallback = _parse_simple_toml(toml_text)
    assert parsed_fallback["mcp_servers"]["docs"]["args"] == ["-y", "docs-mcp"]
    assert parsed_fallback["mcp_servers"]["docs"]["env"]["DOCS_TOKEN"] == "${DOCS_TOKEN}"

    src = tmp_path / "codex_gem"
    (src / ".gemini" / "skills" / "gem").mkdir(parents=True)
    (src / ".agent" / "skills" / "ag").mkdir(parents=True)
    (src / ".codex").mkdir(parents=True)
    (src / ".gemini" / "skills" / "gem" / "SKILL.md").write_text(
        "---\nname: gem\ndescription: Gemini skill\n---\n\nRun checks.\n",
        encoding="utf-8",
    )
    (src / ".agent" / "skills" / "ag" / "SKILL.md").write_text(
        "---\nname: ag\ndescription: Agent directory skill\n---\n\nRun checks.\n",
        encoding="utf-8",
    )
    (src / "GEMINI.md").write_text("Prefer deterministic tests.\n", encoding="utf-8")
    (src / ".codex" / "config.toml").write_text(toml_text, encoding="utf-8")

    reg = AdapterRegistry()
    reg.discover_entry_points()
    bundle = reg.convert(src)
    assert {"gem", "ag"} <= {s.name for s in bundle.skills}
    assert [r.name for r in bundle.rules] == ["gemini-instructions"]
    assert [m.name for m in bundle.mcp_servers] == ["docs"]
    assert bundle.mcp_servers[0].env["DOCS_TOKEN"] == "${DOCS_TOKEN}"
    assert "[REDACTED]" in bundle.mcp_servers[0].env["API_KEY"]
    assert any(d.code == "secret_redacted" for d in bundle.diagnostics)


def test_openapi_adapter_generates_and_activates_http_tools(tmp_path: Path) -> None:
    spec_path = tmp_path / "openapi.json"
    spec_path.write_text(
        json.dumps(
            {
                "openapi": "3.0.3",
                "info": {"title": "Widget API", "version": "1.0.0"},
                "servers": [{"url": "https://api.example.com"}],
                "paths": {
                    "/items/{item_id}": {
                        "get": {
                            "operationId": "getItem",
                            "summary": "Fetch widget by ID",
                            "parameters": [
                                {"name": "item_id", "in": "path", "required": True, "schema": {"type": "string"}},
                                {"name": "verbose", "in": "query", "required": False, "schema": {"type": "boolean"}},
                            ],
                        }
                    },
                    "/items": {
                        "post": {
                            "operationId": "createItem",
                            "summary": "Create a widget",
                            "requestBody": {
                                "required": True,
                                "content": {"application/json": {"schema": {"type": "object", "properties": {"name": {"type": "string"}}}}},
                            },
                        }
                    },
                },
            }
        ),
        encoding="utf-8",
    )

    reg = AdapterRegistry()
    reg.discover_entry_points()
    bundle = reg.convert(spec_path)
    assert [e.name for e in bundle.extensions] == ["openapi-widget-api"]

    dest = tmp_path / "volt_dest"
    reg.materialize(bundle, dest)
    tool_reg = ToolRegistry()
    ext_rt = ExtensionRuntime(tool_registry=tool_reg)
    loaded = ext_rt.load_from_path(dest / ".volt" / "extensions" / "openapi-widget-api", scope="project")
    assert loaded is not None
    assert ext_rt.activate_all() == ["openapi-widget-api"]

    get_spec = tool_reg.get("getItem")
    post_spec = tool_reg.get("createItem")
    assert get_spec is not None and get_spec.read_only is True and get_spec.permission == ToolPermission.ALLOW
    assert post_spec is not None and post_spec.read_only is False and post_spec.permission == ToolPermission.CONFIRM


def test_compat_bridge_injects_external_rules_only_when_present(tmp_path: Path) -> None:
    clean_dir = tmp_path / "clean"
    clean_dir.mkdir()
    assert CompatRuleProvider(max_chars=3000).provide([{"role": "user", "content": "hi"}]) == []

    proj = tmp_path / "with_rules"
    (proj / ".cursor" / "rules").mkdir(parents=True)
    (proj / ".cursor" / "rules" / "always.mdc").write_text(
        "---\nalwaysApply: true\n---\n\nAlways validate schemas with Pydantic.\n",
        encoding="utf-8",
    )
    (proj / ".cursor" / "rules" / "scoped.mdc").write_text(
        "---\ndescription: TS formatting rule\nglobs: '*.ts'\nalwaysApply: false\n---\n\nUse strict mode.\n",
        encoding="utf-8",
    )

    model = DeterministicToolcallModel(
        outputs=[
            make_toolcall_output(
                "done",
                [{"id": "c1", "type": "function", "function": {"name": "bash", "arguments": '{"command": "echo ok"}'}}],
                [{"tool_name": "bash", "command": "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT\nok", "tool_call_id": "c1"}],
            )
        ]
    )
    with create_session(
        profile="developer",
        cwd=proj,
        user_config_dir=tmp_path / "cfg",
        sessions_dir=tmp_path / "sessions",
        extensions=[COMPAT_BRIDGE_EXTENSION],
        approve_project=True,
        yolo=True,
        model=model,
    ) as session:
        assert session.agent.context_pipeline is not None
        built = session.agent.context_pipeline.build([{"role": "user", "content": "Check context"}], agent=session.agent)
        rendered = "\n".join(str(m.get("content", "")) for m in built.messages)
        assert '<external_rule name="cursor-always">' in rendered
        assert "Always validate schemas with Pydantic." in rendered
        assert "<external_scoped_rules>" in rendered
        assert "cursor-scoped" in rendered
