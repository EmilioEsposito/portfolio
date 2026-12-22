# Codex hooks

[`hooks.json`](../hooks.json) registers the same protections Claude Code uses. The rules
themselves live in [`.claude/hooks/`](../../.claude/hooks/README.md), with the reasons for
each decision; [`guard.sh`](guard.sh) adapts them for Codex.

| Shared guard's answer | Claude Code | Codex |
| --- | --- | --- |
| `ask` | Prompts the user | Blocks the call and tells the agent why |
| `allow` | Runs without a prompt | Normal Codex approval applies |
| No decision | Normal permissions apply | Normal Codex approval applies |

Codex does not support `ask` from a `PreToolUse` hook: it reports an error and runs the
call anyway. Blocking is the closest safe answer. To make a blocked production change, use
the provider's dashboard or have the user approve another route.

- **Trust:** Codex runs a hook only after you trust it, and any edit to its entry in
  `hooks.json` needs trust again. Run `/hooks` in Codex after pulling a change here.
- **Which copy runs:** in a linked worktree Codex reads the primary checkout's
  `hooks.json`, so the commands resolve scripts there too. Pull `main` in the primary
  checkout for a change to take effect.
- **Tool names:** the matchers accept any server name, and a hyphen or an underscore.
  When you add a tool in `.claude/settings.json`, add it here; a test compares them.

```bash
echo '{"tool_name":"mcp__neon__run_sql","tool_input":{"sql":"DELETE FROM t"}}' | ./guard.sh neon
# exit 2, reason on stderr
echo '{"tool_name":"mcp__neon__run_sql","tool_input":{"sql":"SELECT 1"}}' | ./guard.sh neon
# exit 0, no output
```
