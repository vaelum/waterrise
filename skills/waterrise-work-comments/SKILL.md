---
name: waterrise-work-comments
description: Answer, apply and resolve the comments on a plan, report, note or review as the user writes them in its planning page, without starting a plan's steps; on an app item (`a-…`, comments on a running web app) coordinate an agent per thread while the app runs — `/waterrise-work-comments <item>`, the short name for the waterrise MCP server's `work_comments` prompt.
argument-hint: <item>
disable-model-invocation: true
---

!`python3 "${CLAUDE_SKILL_DIR}/../../waterrise/mcp/server.py" --prompt work_comments "$ARGUMENTS"`
