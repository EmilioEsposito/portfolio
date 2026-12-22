# Open work

These are exploratory follow-ups, not current system behavior or delivery commitments.
The module READMEs describe the shipped architecture.

- Sernia connector tool coverage: [connector backlog](../apps/sernia_mcp/TODOS.md).
- Sernia AI: evaluate event debouncing, conversation deduplication, notification
  routing, and voice-transcript processing as operational needs justify them.
- Leasing: evaluate event-driven Gmail processing before replacing scheduled
  checks. Keep existing escalation and leasing workflows until replacements are verified.
- Tests: consider opt-in ClickUp custom-field create/update coverage with dedicated test data.
- Document automation: explore template-based DOCX generation.

APScheduler runs all scheduled work; see [scheduler status](../api/src/schedulers/README.md).
