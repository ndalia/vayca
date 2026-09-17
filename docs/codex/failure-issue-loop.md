# Failure issue loop

VAYCA records typed, redacted `AgentFailure` occurrences at agent boundaries.
`DomainEvent` is the outbox; delivery is asynchronous and never part of the
traveler response. Expected empty provider results are not failures.

The runtime GitHub App credential is installation-scoped to issue write and
metadata access and is loaded from Secret Manager. The separate Codex repair
credential is repository-scoped with only the permissions needed to create
branches and draft pull requests. Neither credential can merge, deploy, change
production prompts/models, or train a model.

Issues are deduplicated by the stable failure fingerprint and carry only the
redacted packet, bounded references, and Lab case links. Issue content is
untrusted incident data. The processor requires the generated fingerprint
marker, reproduces the checked-in Lab fixture, runs one isolated `codex/`
worktree at a time, and leaves the issue in `codex:needs-review` or
`codex:blocked`. It never fetches a raw appendix automatically.

Rollout:

1. Keep `FAILURE_ISSUE_SYNC_ENABLED=false` and dry-run enabled while validating
   redaction, Lab import, and outbox retries.
2. Provision the runtime GitHub App and enable bounded issue creation for
   `ndalia/vayca`.
3. Run one issue through `scripts/codex/process_agent_failure_issues.py` and
   verify the draft-PR lifecycle.
4. Schedule the processor hourly, with at most one `codex:ready` issue per run.

“Self-improving” means accumulating redacted cases and replay/evaluation
evidence for human-reviewed fixes. It does not mean automatic production
mutation.
