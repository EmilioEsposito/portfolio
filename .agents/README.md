# Agent setup

Claude Code and Codex both work in this repository. Shared content lives in one place,
and each tool's folder holds only what that tool needs to load it.

| Part | Shared source | Claude Code | Codex |
| --- | --- | --- | --- |
| Instructions | `AGENTS.md`, root and nested | Read directly (2.1.277+) | Read directly |
| Review rules | `AGENTS.md`, "Code Review Rules" | Read by [`@claude review`](../.github/CLAUDE_REVIEW.md) | Read by `@codex review` |
| Skills | `.agents/skills/<name>/` | Symlink in `.claude/skills/` | Read directly |
| Checks | [`scripts/check.sh`](../scripts/check.sh) | Also a Stop hook in cloud sessions | Run from the instructions |
| Production guards | `.claude/hooks/*-guard.sh` | [Hooks](../.claude/hooks/README.md) that ask | [Adapter](../.codex/hooks/README.md) that blocks |
| Python formatting | `.claude/hooks/ruff-format.sh` | PostToolUse hook | PostToolUse hook |
| Command permissions | none | `.claude/settings.json` | User's own Codex settings |
| Cloud and worktree setup | [`scripts/worktree-*.sh`](../docs/WORKTREES.md) | [`.claude/`](../.claude/README.md) | `.codex/environments/`, `.codex/setup.sh` |

Do not add a `CLAUDE.md` or `CLAUDE.local.md`: Claude Code stops reading `AGENTS.md`
when it finds one.

## Where a new rule goes

1. A command or call that cannot be undone: a guard or a deny rule, in both tools.
2. Something a program can check: a test, a lint rule, or `scripts/check.sh`.
3. A procedure for one kind of task: a skill.
4. A fact the code does not show, or a call for judgment: `AGENTS.md`, with its reason.

When a new model arrives, reread the instructions and remove whatever it no longer needs.

## Add a skill

Create `.agents/skills/<name>/SKILL.md` with `name` and `description` frontmatter, then
link the folder: `ln -s ../../.agents/skills/<name> .claude/skills/<name>`.
`agent-browser` is deliberately not linked, because Claude Code has its own browser tools.
Skills installed from elsewhere are recorded in `skills-lock.json`; do not edit those.

`scripts/tests/agent-setup.test.cjs` checks that both tools guard the same calls, that
hook scripts exist, and that skills load. It runs in CI with `pnpm test:security`.
