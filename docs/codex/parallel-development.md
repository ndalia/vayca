# VAYCA parallel development

Use the four permanent worktrees created by `scripts/codex/worktrees.sh` as narrow
implementation lanes. The worktrees share Git history but have independent files, indexes,
branches, dependency directories, and local generated state.

## Workflow

1. Stabilize an architecture decision or shared contract first when multiple lanes need it.
2. Fetch `origin` and branch each worktree from the current integration baseline
   (`origin/master`), not a stale local branch.
3. Give each agent one workstream prompt from `docs/codex/workstreams/` and keep it inside that boundary.
4. Each agent traces its own execution path, tests its changes, and reports shared interfaces or dependencies.
5. Use the project `explorer`, `reviewer`, and `test-reviewer` subagents for read-only evidence on meaningful changes.
6. Review each worktree diff yourself before integration; a clean worktree is not proof that behavior is correct.
7. Integrate branches deliberately, in dependency order, from the integration checkout.
8. Refresh or rebase cross-worktree branches only when you choose; agents must not do that automatically.
9. Publish each cohesive workstream as a GitHub pull request. Keep verification,
   independent evaluation, review findings, and follow-up in the PR; merge only after the
   applicable checks and final review are clear.

Do not parallelize tasks that are simultaneously inventing both sides of the same unstable
interface. Define and stabilize the shared contract, integrate it, then parallelize the
downstream implementations. Database/schema changes are their own dependency unless a
workstream explicitly owns the migration and disposable-database verification.

## Safe environment boundary

The repo contains ignored `.env` files. The existing checkout has local provider/admin/test
credentials in ignored files, so they are deliberately not copied into managed worktrees and
are not listed in `.worktreeinclude`. `scripts/codex/setup-worktree.sh` creates ignored
`.env` files from the tracked `.env.example` files only when absent; fill secrets through
your local secret mechanism. Each worktree needs its own dependency install. PostgreSQL and
PostGIS test databases are not started or migrated automatically because they are shared
state; use a dedicated local `vayca_test` database per the repository gate.

## Commands

From the repository checkout:

```sh
scripts/codex/worktrees.sh list
scripts/codex/worktrees.sh create --setup
```

Override the permanent worktree location with `VAYCA_WORKTREE_ROOT=/path/to/root`. The
helper never resets, prunes, overwrites, merges, or rebases an existing worktree.
