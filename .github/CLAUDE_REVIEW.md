# Reviews by Claude

Comment `@claude review` on an open pull request, and Claude Opus reviews it. Problems appear as
comments on the lines they are about, followed by one comment with the heading "Claude review" and
the result, even if there is nothing to report. GitHub shows `github-actions` as the author of them
all. Words after the command narrow the review: `@claude review only the migrations`.

[The workflow](workflows/claude_review.yml) runs the `code-review` skill that comes with Claude Code,
with the "Code Review Rules" in [AGENTS.md](../AGENTS.md).

The 👀 on a comment comes from the Claude GitHub app and appears without this workflow too, so it
does not mean that a review has started. The Actions tab shows whether one has.

## Setting it up

Reviews use the owner's Claude subscription, through a token that lasts a year.

```bash
repo=EmilioEsposito/portfolio

# An environment that only main can use, so that no other branch can read the token
gh api -X PUT repos/$repo/environments/claude-review \
  -F 'deployment_branch_policy[protected_branches]=false' \
  -F 'deployment_branch_policy[custom_branch_policies]=true'
gh api repos/$repo/environments/claude-review/deployment-branch-policies -f name=main

claude setup-token   # signs in with the browser and prints the token
gh secret set CLAUDE_CODE_OAUTH_TOKEN --repo $repo --env claude-review   # asks for it
```

To renew the token, repeat the last two commands. To turn reviews off, disable the workflow in the
Actions tab.

## What it may do

A pull request can contain text that tries to give Claude orders, and the job holds a token.

- Only a comment by the owner starts a review, and pull requests from forks are refused.
- The job starts from `main` and never runs the pull request's code. Claude reads the change from Git.
- Claude can read the checkout and write review comments. Everything else is refused, such as other
  commands, web pages, and files outside the checkout. A step of the workflow posts the result.
- The job's GitHub token can comment on pull requests but not push code or merge.
- GitHub runs the workflow from `main`, so a change to it has no effect until it is merged.
