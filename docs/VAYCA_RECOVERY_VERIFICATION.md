# Local recovery proof and rollout boundary

## Implemented and exercised

The private local storage provider now syncs file bytes and the parent directory
after an atomic replacement. New directories are created with mode `0700` and
temporary/replaced files retain mode `0600`. Existing directory permissions are
not silently changed. A file or directory sync failure does not acknowledge capture;
a same-key retry can complete without leaving temporary files. Object keys that
resolve to the storage root are rejected before any temporary file can be created
outside that root. This is a POSIX local-disk contract, not a shared cloud store.

The recovery integration test uses native `pg_dump` and `pg_restore`, a private
media copy, and SHA-256 comparisons on an explicitly disposable local database.
The restore target is allowlisted to `vayca_test` or `vayca_intake_test_0904` on
loopback; no application `DATABASE_URL` is used as a fallback. Credentials go through
a minimal child environment, not command arguments or emitted subprocess output.
The dump is mode `0600` inside a mode `0700` test directory.

The test closes its writers, backs up all application/checkpoint tables, moves
synthetic media aside recoverably, damages synthetic trip/attachment state, and
restores the database and media. Fresh service/checkpointer instances then prove:

- The original trip and exact captured bytes are recovered.
- Another user in the same tenant and a user in another tenant cannot resolve the
  attachment or access the trip through the application authorization boundary.
- The owned checkpoint is recovered; another thread's lookup has no checkpoint.
- The inbox's durable reply stage still points to the original outbox delivery.
- A fresh inbox runtime completes that interrupted job without creating another reply.
- An uncertain delivery remains `unknown`; dispatch returns without a channel send.

The storage checks also exercise actual fsync calls and file/directory permissions,
simulate both sync-failure boundaries, verify atomic replacement/retry, and reject
invalid root/traversal keys. These do not simulate hardware power failure.

## Repeat the disposable proof

From `services/vayca-agent`, with the existing disposable local Postgres running:

```sh
APP_ENV=test CI=true \
TEST_DATABASE_URL=postgresql+asyncpg://neha@127.0.0.1:5432/vayca_intake_test_0904 \
.venv/bin/pytest -q tests/providers/test_storage_durability.py tests/integration/test_backup_restore.py
```

This command restores and replaces state in that disposable database. Never point
integration fixtures at live trip data. Native Postgres client tools must be installed
and compatible with the server; absence or command failure fails the test rather
than skipping the gate. CI now installs `postgresql-client` before running the suite.
Local tools used for the proof were PostgreSQL 14.17; GitHub execution remains unverified.
The full Python suite passes 321 tests with two existing deprecation warnings;
the final recovery test was rerun after adding actual inbox-resume assertions.
Python lint/format, changed Markdown/YAML formatting, and Actionlint pass locally.

## Required before a real migration or recovery

This is an operator checklist, not authorization to execute it:

1. Approve the exact source, backup destination, restore target and maintenance
   window. Verify encrypted backup storage, restrictive access, available space and
   the database/client versions. Do not place real dumps or media in Git or CI artifacts.
2. Stop new intake and all inbox/delivery/monitor writers. Verify no process can
   send or mutate while capturing a consistent database plus media snapshot. Include
   LangGraph checkpoints, migrations, attachment metadata and the delivery ledger.
3. Create the database dump and media copy, recording hashes and capture time in a
   protected manifest. Validate the archive and every media hash before attempting
   restore. Missing media is a failure, not an empty successful trip.
4. Restore into a separate approved target first; verify owned data, media hashes,
   migrations/checkpoints, negative tenant checks and inbox/outbox states. Do not
   start send-capable workers during this proof. Retain the original source/snapshot.
5. Reconcile external actions and deliveries before enabling workers. A backup cannot
   prove whether a send occurred after its capture time. Hold potentially affected
   pending/retry work for review; never reset uncertain deliveries to pending merely
   to make the queue drain. Record approval before cutover or recipient sends.

## Still open

No real trip database was backed up, restored or migrated. No live media was moved
or deleted. Only synthetic disposable records were replaced, and the synthetic
source media was retained beside the restore within pytest's temporary directory.

Production backup automation/retention, encryption and restore access, measured
recovery objectives, post-snapshot delivery reconciliation, real-data migration
rehearsal and deployed filesystem durability remain gates. The current GKE API
filesystem is still ephemeral and is not made persistent by this change; an approved
private object store/shared durable volume and matching worker rollout are required
before unattended use. Existing local directories need a separately scoped permission
review. No cloud resources, accounts, services, or recipients were changed.
