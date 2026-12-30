# Team Knowledge

The team edits private Markdown at `/team/knowledge`. The API under
`/api/sernia-knowledge` accepts verified staff sessions. The same verified primary
administrator as Push devices can edit, review, and publish. Requests never choose
their own identity, visibility privileges or publication author.

- **Team** publications are readable by staff and the agent. Only the published
  version appears in agent queries. A playbook's stable name is
  `.claude/skills/<name>/SKILL.md`. Publishing a playbook or instruction can
  affect what the model does. Tool permissions stay in code.
- **Private** publications, version history and pending drafts are visible only
  to the administrator. Changing visibility to private stops future team reads.
  It cannot remove a copy already in a chat, export or running model session.
- **Reports** are external evidence. An agent can record them using an incoming
  Gmail or Quo identifier. The service verifies the channel and direction and
  deduplicates by source, subject and category. A match proves the source exists.
  It does not verify the model's summary or authorize changes. Corrections append
  a new report, retain the prior entry and cannot replace a human correction by
  way of an agent tool.

The external MCP offers an approval card only to the same verified primary
administrator for their own team playbook drafts created through MCP. The
[host](../sernia_mcp_host/playbook_review.py) checks fresh OAuth identity and
compares the reviewed version before entering the same locked publication
flow. Other drafts require the signed-in editor. Scheduled checks and the
in-process agent cannot invoke either publication path.

`service.py` owns validation and publication. Commit using the caller's transaction.
`published_document` and `published_documents` exclude private and unpublished text.
`propose_document` creates a draft with a fixed parent. Link to
`/team/knowledge?revision=<id>` for review. Publishing compares the draft's parent
with the current publication under a row lock. If another change won, review the
new text and reapply the edit. Restoring a previous version creates a fresh draft.
`import_document` is deliberately insert-only and unavailable through the API.

Tests use made-up documents, provider events and a rolled-back local transaction.
Run `uv run pytest -q api/src/tests/test_sernia_knowledge.py` on the test database.
