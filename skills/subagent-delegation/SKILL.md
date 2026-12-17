---
name: subagent-delegation
description: Delegate broad read-only exploration or code review to bounded scout/reviewer subagents before editing parent workspace files.
allowed-tools: delegate_subagent read_file search_code
---

# Subagent Delegation Strategy

1. Use `delegate_subagent(role="scout", task=...)` when scanning unfamiliar modules so file-search chatter stays isolated in the child context.
2. Request exact file paths, symbol names, and minimal line snippets from `scout`.
3. Keep fixes and edits in the main session or a tightly bounded `worker` subtask, then use `delegate_subagent(role="reviewer", task=...)` for regression review.
4. Keep subtasks self-contained; subagents do not inherit parent conversation turns.
