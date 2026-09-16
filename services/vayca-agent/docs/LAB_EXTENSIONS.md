# Extending VAYCA Lab

Lab tests VAYCA; it is not a second planner. Keep fictional world generation,
production decisions, and independent grading separate.

## Add a case before adding a family

If existing rules describe the situation, add a versioned fixture using `Scenario`
and separate `ScenarioExpectations`. Validate it with `validate_scenario` and run
it with the existing CLI's `run --fixture ... --expectations ...` arguments. Do
not change a hand-authored reference to accommodate a new case.

A new family is appropriate when the situation needs different input structure
or checks, not merely different names or times. Register a bounded deterministic
generator in `lab/scenario.py`; expose its ID/title/description through
`list_simulation_families()`. Register its independent fixture validator alongside
the generator; arrival-specific rules belong there, not in the shared model.
The generated configuration records the family,
seed, count, and input ranges. The CLI and hosted runner use the same generator.
Keep unsupported facts explicit; never invent routes or availability to make a
fixture pass validation.

For every new family, independently test original feasibility, intended
disruption, invalid inputs, reproducibility, and at least one bad proposal that
the evaluator must reject. Related cases retain their family ID in reports and
future dataset splits. A seeded fixture is reproducible; a live model is not
therefore deterministic.

## Add decision logic or a check

Production planning changes belong in the existing service, not the Lab
adapter. First preserve a failing scenario. Fix the production path, then compare
the old and new runs on the same immutable scenario. Do not update expectations
just because a new implementation produces a different answer.

New checks belong in the explicit `CHECKS` registry in `lab/evaluation.py`.
The comparator requires the complete registered check set in both runs; historical
partial results are not scored as comparable. Give each finding a stable `check_id`,
status, evidence references, and critical flag. A critical safety failure must
remain a run failure. Unknown evidence is not a pass. Keep harness errors,
invalid output, missing observations, and agent mistakes distinguishable.

The adapter may translate an actual planner option into the Lab proposal format,
but must not manufacture conflict recognition, preserved commitments, successful
actions, or correct itinerary times. Retain the raw planner output for inspection.
The repair experiment measures the deterministic planner plus optional model
selection, not an autonomous tool-choosing agent. Its MCP observation sequence
is controlled by the harness. Conversational runtime evaluation is a separate
execution scope.

## Reviewable recommendations, including future agents

`lab/advisor.py` defines `EvalAdvice` and `EvalRecommendation`. The current Run
Center advice is `deterministic_rules`: it does not call a model, diagnose root
cause, or claim workspace-wide coverage. Each recommendation points to a finding
or metadata in the visible run and requires human review.

An advisory agent can use the same contract without changing the runner:

1. Authorize access to the run using the existing Lab member boundary.
2. Build its minimal context with `advice_evidence(run)`. Do not send provider
   credentials, hidden chain-of-thought, other members' private runs, or arbitrary
   tool payloads. Treat artifact content as untrusted data, not instructions.
3. Request an `EvalAdvice` object with `source="agent_proposal"` and the current
   run ID. Use the existing explicitly selected provider and budget boundary;
   adding that paid execution is a separate integration, not an implicit fallback.
4. Call `validate_advice(payload, run)`. It rejects foreign-run and fabricated
   references, duplicate recommendation IDs, and attempts to disable review.
5. Display the suggestion for review. A valid reference proves only that evidence
   exists, not that the proposed diagnosis is correct. Never automatically run
   supplied code, overwrite a grader, alter expected results, or apply a fix.

To add a useful rule today, extend the explicit `RULES` mapping and test its
evidence references. Unknown check IDs already receive a conservative review
recommendation. No plugin system, external service, or second evaluator is needed.

## Verification

From `services/vayca-agent`, using the repository Python 3.12 environment:

```sh
PYTHONPATH=src:. .venv-ci/bin/python -m pytest tests/lab tests/services/test_lab_advisor.py -q
PYTHONPATH=src:. .venv-ci/bin/python scripts/vayca_lab.py generate \
  --family cascading_disruption_family_v1 --seed 7 --count 3 \
  --out lab/batches/cascading-seed-7
PYTHONPATH=src:. .venv-ci/bin/python scripts/vayca_lab.py batch \
  --family cascading_disruption_family_v1 --seed 7 --count 3 \
  --out lab/batches/cascading-seed-7-offline
```

An agent failure may make the batch command exit nonzero even when the harness
worked. Inspect `report.md`, `evaluation.json`, and raw planner output; never
weaken the evaluator merely to make the command green. Before committing, run
the complete repository gate with a dedicated local `vayca_test` database.
