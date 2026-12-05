---
name: waterrise-work-plan
description: Work a plan to the end while the user answers in its planning page — `/waterrise-work-plan <plan>`, the short name for the waterrise MCP server's `work_plan` prompt.
argument-hint: <plan>
disable-model-invocation: true
---

!`python3 "${CLAUDE_SKILL_DIR}/../../waterrise/mcp/server.py" --prompt "$ARGUMENTS"`
