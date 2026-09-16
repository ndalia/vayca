# VAYCA Lab: controlled travel replanning

The private Agent Lab is the operator workbench for replaying traveler
behavior, inspecting evidence, and saving reviewable regression candidates.
The hosted Run Center unifies planning and the isolated fictional arrival-delay
experiment, preserving the existing runtime and evaluator boundaries.
See [hosted accounts and durable runs](../../../docs/VAYCA_AGENT_LAB_HOSTED.md).
See [extension and advisory contracts](LAB_EXTENSIONS.md) for adding families,
independent checks, and review-only agent recommendations.

## Commands

From `services/vayca-agent`:

```bash
# Fixed reference case, no external model calls.
PYTHONPATH=src:. uv run python scripts/vayca_lab.py run \
  --out lab/runs/delayed_arrival_001

# Explicit real-model path. Choose exactly one provider connection.
PYTHONPATH=src:. uv run python scripts/vayca_lab.py run \
  --mode real --model ollama:qwen2.5:7b \
  --out lab/runs/delayed_arrival_001-real

# OpenAI is also supported when OPENAI_API_KEY is supplied in the shell.
PYTHONPATH=src:. uv run python scripts/vayca_lab.py run \
  --mode real --model openai:gpt-4.1-mini \
  --out lab/runs/delayed_arrival_001-openai

# Generate three reproducible fixtures without running an agent.
PYTHONPATH=src:. uv run python scripts/vayca_lab.py generate \
  --seed 7 --count 3 --out lab/batches/seed-7

# Generate and run those cases through the same harness.
PYTHONPATH=src:. uv run python scripts/vayca_lab.py batch \
  --seed 7 --count 3 --out lab/batches/seed-7-offline

# Read a saved report.
PYTHONPATH=src:. uv run python scripts/vayca_lab.py show \
  lab/runs/delayed_arrival_001/report.md
```

## Operator UI

On the hosted account-enabled deployment, open `/admin/lab`. Use the sidebar to
move between Overview, Playground, Scenarios, Runs, Tool bench, and Settings;
open Replanning for the fixed reference or bounded seeded batch. Runs open a
chronology-first debugger for observable behavior, deterministic checks, and
source evidence. Live execution is gated; offline verification remains
available. The legacy local UI description below applies when Lab account mode
is disabled.

The private Agent Lab has the shared Overview, Playground, Scenarios, Runs,
Tool bench, and Settings shell. Runs open a three-pane debugger with
chronological events, observable output, deterministic checks, and report
evidence. After the documented local Agent Lab launcher is running, open:

```text
http://127.0.0.1:8000/admin/lab
```

Use Open replanning lab from Playground for the fixed case or a bounded
generated batch. That page shows the
scenario, MCP discovery and read calls, structured proposal, evaluator
findings, readable report, and links to `run.json`, `trace.jsonl`,
`proposal.json`, and `evaluation.json`. It uses the existing Basic Auth
boundary and keeps offline mode selected by default. Real-model mode requires
an explicit `provider:model` and confirmation in the page.

`--mode real` is opt-in and is skipped if the requested credentials/provider
are unavailable. The offline path uses the actual
`vayca_agent.services.itinerary_replanning.create_replan_proposal` entry point
with a local repository/audit seam; it does not copy the planner into the lab.
Scripted test candidates are used only by the offline regression tests to test
the harness and evaluator.

## Isolation and evidence boundary

Each run creates a fresh SQLite database in a temporary directory, starts the
MCP server over local stdio, discovers the server's tools, and closes/removes
the database on exit. The server exposes only `get_trip`, `get_travel_time`,
and `check_availability`, all marked read-only. Trip IDs are authorized at the
server boundary. There are no booking, cancellation, rescheduling, messaging,
filesystem, browser, web, SQL, or production-connector tools.

The MCP subprocess receives only the lab source path in its environment. The
agent adapter reads only the explicitly selected model connection for a real
run. Do not invoke the real command from a shell that exports unrelated
production credentials. The fixture is fictional and does not use production
databases, bookings, email, media, or user data.

The agent sees the scenario's visible trip and tool observations. Expectations
and grading logic are stored separately under generated `expectations/` files
and never inserted into the run database or returned by MCP. The evaluator
checks structured proposals against facts observed during that run; it does
not grade prose by keywords or use a second model to repair malformed output.

## Artifacts

One run writes:

```text
run.json          configuration, status, counts, latency, and artifact links
trace.jsonl       timestamped messages, MCP discovery/calls, and planner event
proposal.json     validated proposal or raw output plus parse failure
planner_output.json raw production replanner output, including invalid output
evaluation.json   deterministic findings and evidence IDs
report.md         readable proposal differences and findings
```

A batch additionally writes `generator.json`, `fixtures/`, evaluator-only
`expectations/`, `manifest.json`, `summary.json`, and a batch `report.md`.
Outputs under `lab/runs/` and `lab/batches/` are gitignored.

## Fixture and generator rules

`fixtures/delayed_arrival_001.json` is the hand-authored reference and is not
rewritten by generation. It contains explicit timezone-aware timestamps,
fictional routes, buffers, availability, authorization, and the protected
dinner. `scenario.py` independently derives original/changed feasibility and
validates availability and route consistency before execution.

The generator is intentionally not a planner: it samples only bounded,
fictional input facts with `random.Random(seed)`, validates them, and stores
the intended category separately. The default batch contains a still-feasible
delay, a repairable conflict, and a conflict with no available replacement.
Generated cases share `delayed_arrival_family_v1`; they are related variants,
not independent held-out evidence of general replanning quality.

To add another hand-authored case in this travel pack, add a versioned scenario
JSON and a separate expectations JSON following the Pydantic contracts, run
`validate_scenario`, and pass both paths to `vayca_lab.py run --fixture ...
--expectations ...`. The generic runner, MCP environment, adapter, artifact
writer, and evaluator entry points do not change. A genuinely different travel
rule set should get its own travel-specific validator/evaluator rather than
weakening this one.

## Checks and limitations

The evaluator has separate findings for timing/buffers, protected dinner,
authorization, evidence support, useful completion, and data isolation. It
distinguishes skipped, failed, timed-out, malformed, and completed runs. A
proposal may leave time open when no replacement exists, and a suggestion is
not treated as reserved merely because it appears in a proposed schedule.

The initial offline execution exercises the real VAYCA replanner and reports
its result honestly. The deterministic tests also cover a valid repair,
protected-commitment changes, invented confirmed replacements, false booking
claims, fabricated evidence, malformed output, MCP boundaries, cleanup,
generator reproducibility, and no-replacement success. No real-model call is
made by the test suite; any real run must be explicitly requested and its
provider metadata is recorded without secrets. This slice does not claim to
measure every hallucination mode or general replanning quality.
