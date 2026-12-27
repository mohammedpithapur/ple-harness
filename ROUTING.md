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
