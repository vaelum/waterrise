---
name: waterrise-fix-check
description: Fix what `waterrise check` finds in a project — it plans the fixes as a draft plan, waits for the user's approval in its planning page, then works it — `/waterrise-fix-check <project>`, the short name for the waterrise MCP server's `fix_check` prompt.
argument-hint: <project>
disable-model-invocation: true
---

!`python3 "${CLAUDE_SKILL_DIR}/../../waterrise/mcp/server.py" --prompt fix_check "$ARGUMENTS"`
