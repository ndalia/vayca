# Evaluation infrastructure instructions

This directory owns provider-independent evaluation cases, deterministic metrics, golden
fixtures, and replay/harness helpers. Keep evaluation observations separate from production
execution: do not make the evaluator mutate prompts, production state, Git, or deployments.

Use stable case IDs, bounded synthetic data, blind comparisons, explicit expected artifacts,
and mock mode for pull-request checks. A new regression should include the failing behavior,
the expected evidence-bound result, and the smallest test that would catch its return.

Do not change consumer UI, planner/provider behavior, or database schema from this directory
unless the assigned task explicitly documents a shared contract dependency. Run focused
checks from `services/vayca-agent` and report model/provider/database gates separately.
