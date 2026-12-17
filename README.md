<div align="center">
  <a href="https://github.com/newnol/volt-extensions">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="assets/volt-extensions-banner-dark.svg" />
      <source media="(prefers-color-scheme: light)" srcset="assets/volt-extensions-banner-light.svg" />
      <img alt="Volt Extensions — Modular Capabilities for Volt" src="assets/volt-extensions-banner-dark.svg" width="100%" />
    </picture>
  </a>

  <p>
    <strong>Official Pi-inspired extension &amp; skill pack for <a href="https://github.com/newnol/volt"><code>newnol/volt</code></a></strong> — keeping the agent core minimal while making sub-agents, read-only plan guards, security gates, and telemetry opt-in.
  </p>

  <p>
    <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/Python-%3E%3D3.10-0F172A?style=for-the-badge&logo=python&logoColor=FBBF24&labelColor=0F172A" alt="Python >= 3.10" /></a>
    <a href="LICENSE.md"><img src="https://img.shields.io/badge/License-MIT-F59E0B?style=for-the-badge&labelColor=0F172A" alt="MIT License" /></a>
    <a href="https://github.com/newnol/volt"><img src="https://img.shields.io/badge/Volt%20API-%3E%3D1.0.0%2C%3C2.0.0-38BDF8?style=for-the-badge&labelColor=0F172A" alt="Volt API" /></a>
  </p>
</div>

---

## Philosophy

Following [`badlogic/pi-mono`](https://github.com/badlogic/pi-mono) and [Volt ADR 0007](https://github.com/newnol/volt/blob/main/docs/harness/adr/0007-subagents-as-extension.md), `volt` keeps `HarnessAgent` minimal with `+0.0` prompt bloat when extensions are disabled. Capabilities such as isolated sub-agents and planning guards live here as independently versioned, testable modules registered through Python entry points (`volt.extensions`).

## Installation

```bash
pip install "git+https://github.com/newnol/volt-extensions.git"

# Verify automatic entry-point discovery in Volt
volt ext list
```

## Included Extensions (`volt.extensions`)

| Extension | Permissions | Summary |
| :--- | :--- | :--- |
| `subagents` | `tools:register`, `commands:register`, `hooks:read`, `session:write` | Delegates isolated tasks to role-scoped child sessions (`scout`, `reviewer`, `worker`) linked via `parent_session_id` and one-way `CancelToken.create_child()`, enforcing `max_depth`. |
| `plan-guard` | `hooks:mutate`, `commands:register` | Adds `/plan` toggle + fail-closed `tool_call` gate blocking file writes/mutating commands while planning. |
| `permission-gate` | `hooks:mutate` | Fail-closed `tool_call` gate blocking destructive shell patterns (`rm -rf /`, `mkfs`, `chmod -R 777 /`, force pushes). |
| `protected-paths` | `hooks:mutate` | Fail-closed `tool_call` gate preventing accidental edits to `.env`, `.git/config`, SSH keys, and `secrets.*`. |
| `git-checkpoint` | `hooks:read`, `session:write` | Records git `HEAD` and working-tree status snapshots as structured session entries. |
| `cost-telemetry` | `hooks:read`, `session:write` | Tracks per-turn token usage, emits configurable USD threshold warnings, and stores run summaries. |
| `compat-bridge` | `context:provide`, `hooks:read` | Opt-in budget-capped `ContextProvider` bridging `.cursor/rules/*.mdc`, `.cursorrules`, and `GEMINI.md` without polluting core. |

## Universal Ecosystem & Protocol Adapters (`volt.adapters`)

Verify installed converters with `volt adapt list` and preview or convert any external package into lazy `.volt/` artifacts with `volt adapt inspect <path>` / `volt adapt convert <path> --to .`:

| Adapter | Priority | Converts Into Volt |
| :--- | :--- | :--- |
| `claude-code` | `40` | `.claude/skills`, `.claude/commands/*.md`, `.claude/agents/*.md`, `CLAUDE.md`, `.mcp.json` (+ hook migration warnings) |
| `cursor` | `40` | `.cursor/rules/*.mdc` (globs + `alwaysApply`), `.cursorrules`, `.cursor/mcp.json` |
| `pi-mono` | `40` | `.pi/skills`, `.pi/prompts`, `package.json` `pi` manifests, and TS extension stubs |
| `codex-gemini` | `45` | `.codex/skills`, `.gemini/skills`, `.agent/skills`, `GEMINI.md`, `.codex/config.toml` MCP servers |
| `openapi` | `50` | OpenAPI 3.x JSON/YAML specs into typed Volt HTTP `ToolSpec` extensions (`GET`/`HEAD` `ALLOW`, mutations `CONFIRM`) |

## Included Skills (`skills/`)

Install or point `volt` to `skills/` (packaged with [`skills/skill-package.json`](skills/skill-package.json)):

- `systematic-debugging` — Minimal reproduction -> root cause -> fix -> regression check workflow.
- `empirical-ablation` — Controlled ablation methodology with uncertainty intervals and integrity checks.
- `subagent-delegation` — Guidance for delegating read-only codebase reconnaissance (`scout`) vs bounded fixes (`worker`).

## Subagents Extension Usage

```python
from volt import create_session
from volt_extensions.subagents import EXTENSION as SUBAGENTS_EXT

with create_session(
    profile="developer",
    model="gpt-4o",
    cwd=".",
    extensions=[SUBAGENTS_EXT],
    extension_configs={
        "subagents": {
            "max_depth": 1,
            "default_step_limit": 12,
            "default_cost_limit": 2.00,
        }
    },
) as session:
    result = session.run("Use delegate_subagent with role='scout' to map src/ before fixing the bug.")
```

## Development

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
ruff check src tests
pytest -v
```
