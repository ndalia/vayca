---
name: vayca-feature-completion
description: "Run VAYCA's manager-led workflow for substantive feature work or meaningful bug fixes: inspect execution paths, define acceptance criteria, route bounded work, verify behavior with tests/evals/product inspection, independently review, repair failures, and report evidence. Do not use for trivial edits, explanations, or documentation-only changes."
---

# VAYCA feature completion

Use this skill for a substantive VAYCA implementation or bug-fix request.

1. Read `AGENTS.md` and `docs/codex/agent-workflow.md`. Inspect the actual
   execution path, relevant tests/evals, package scripts, CI, and current diff
   before editing.
2. State the requested outcome, observable acceptance criteria, verification plan,
   dependency DAG, bounded workstreams, and implementation state internally. Route
   architecture/contracts, UI, backend, travel intelligence, integrations, evals,
   and review to the repository specialists only when that reduces risk or latency.
3. Stabilize shared contracts before parallel implementation. Keep workers in their
   assigned worktrees and scope; never merge, rebase, switch another worktree, or
   silently widen ownership.
4. Implement the smallest cohesive change. Preserve VAYCA invariants and existing
   configuration. Do not treat generated code, compilation, or an agent summary as
   proof of behavior.
5. Run the applicable static checks, targeted tests, integration tests, reusable
   behavioral evals, and actual product inspection. Use the repository's discovered
   commands, including the full CI gate when committing.
6. Ask `evals` to falsify the completion claim and `reviewer` to inspect the actual
   diff. Diagnose and repair concrete failures, then rerun verification and
   regression checks. Do not retry blindly or downgrade an unrun gate.
7. Report only evidence-backed status: `VERIFIED`, `IMPLEMENTED BUT UNVERIFIED`,
   `BLOCKED`, or `FAILED`. Include changed files, shared contracts, exact checks,
   independent eval/review results, and remaining dependencies.

The source of truth for the full gate and VAYCA-specific invariants is
`docs/codex/agent-workflow.md`.
