# Task-local strategy routing

The thin pipeline selects one workflow per task after parsing the declared outputs and before
starting the builder. It uses the brief and output extensions including declared archive
members. It does not read benchmark identifiers, grader files, prior rewards or other jobs.
No additional model request is needed to classify the task. The selected route changes the
order of checks and can enable optional tools, so execution cost can still change.

| Workflow | Decision | Behavior |
| --- | --- | --- |
| Numerical | Calculation, simulation, estimate or sizing | Prioritize workbook probes and table checks. |
| Optimization | Explicit objective | Check constraints first, reserve review time on long packages and offer choose_joint for compatible discrete cost problems. |
| Geometry | Requested model output or model creation | Prioritize shape, dry-run and IFC checks. Reserve review time on long packages. |
| Compliance | Review, audit or decision | Prioritize governing revisions, register lint and trace checks. Use the rule review for relevant packages. |
| General | No clear match | Use the default check order without specialist instructions. |

All common checks remain in the sequence, subject to their usual file and configuration guards.
A workbook probe or numeric rule requires an applicable file and a well-formed binding.
A route log records the chosen policy, not proof that any specific tool ran. Up to two
discipline hints inform the builder and break ties among unverified excerpts. A confirmed
failure always outranks an unverified suggestion. Review decisions remain per task.

## Experiment controls

The branch enables PLE_ROUTER in submission.yaml. Set PLE_ROUTER=0 for the original behavior.
The explicit environment switches override optional features. In particular, do not blindly
copy forced zeros for PLE_CSV_INTEGRITY, PLE_WORKBOOK_PROBE, PLE_EXEC_RULES,
PLE_REVIEW_RESERVE or PLE_RULE_REVIEW from earlier ablations into a router trial.
The joint solver is only offered on eligible routes and when plekit is installed.

Compare equal models, tasks and budgets. Record route, actual check counts, grader reward,
timeouts, API limits and regressions per task. Keep missing rewards distinct in diagnostics.
Also report the competition-style mean with no-result tasks scored as zero. Avoid choosing
a route by looking up a development task's best recorded reward. These are heuristic policies,
not learned estimates of performance.

## Specialist experiment

With PLE_ROUTER=1 and PLE_SPECIALISTS=1, the thin builder receives up to two
domain procedures and their matching check tools. Disable any profile with
PLE_SPECIALIST_<UPPERCASE_DOMAIN>=0. The profiles share a builder, memory,
budget and export gates. The code in specialists.py defines input units,
assumptions and failure recovery. No separate model is launched per domain.
Unsupported tasks keep the shared workflow. A model may skip an inapplicable
tool. A computed result checks the supplied numbers only. It cannot establish
source accuracy, code compliance or whether the delivered file is correct.

Compare the nine rewards against the corresponding REPAIR runs. Record tool
availability separately from validated calls. Router, preview, checks and
request pacing changed together, so the comparison measures the combined
configuration. A missing reward is not a zero.
