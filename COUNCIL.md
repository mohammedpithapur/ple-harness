# Engineering design review

This branch builds on the pinned ASSURED version. Twenty AI reviewer roles considered how to improve feasibility, evidence and delivery. The following decisions summarize their recommendations and the implementation limits. The reviewers do not run inside a benchmark job.

## Decisions

| Reviewer roles | Concern raised | Decision |
|---|---|---|
| Constraint programming, numerical methods, cost estimating | Equal resource totals can conceal incompatible designs. Equal grand totals can conceal line errors. | Preserve option identities. Use exact decimals, signed bounds, dependencies, exclusions and independent replay. Reconcile every required extension. |
| MEP routing, BIM interoperability, hydraulics | A clear centerline might still violate port placement, bend radius or residual pressure. | Generate orthogonal candidates with inflated obstacles, try alternate installation orders and recheck the export. Require independent hydraulic and fitting checks. |
| Electrical, structural, geotechnical, thermal, fire safety | An economical nominal configuration can fail another governing case. | Supply mandatory checks by group. Screen each scenario before comparing cost. Recheck changed assumptions and treat missing evidence as unknown. |
| Scheduling, systems engineering, reliability | Precedence alone misses double bookings. Unbounded search can lose an existing draft. | Keep the existing temporal and capacity checks. Limit nodes, search time, route states and mutation work. Retain the verified candidate during repairs. |
| Verification, requirements, security | Passing a supplied rule does not prove completeness. Untrusted input must not execute as a verifier. | Replay declarative checks against declared files. Mutate isolated rows in memory. Keep the current evidence ledger private. Separate format checks from content review. |
| ML integration, statistical validation, architecture | Optional tools may be ignored. More stages could consume time without adding evidence. | Give the builder relevant examples, check available evidence automatically and request one targeted follow-up. Separate offers from recorded usage and output replay. Test against independent references. |

## Operating limits

- The model must extract inputs, identify the governing cases, and construct the model. A missing condition in that model can produce a falsely reassuring result. Review original sources separately.
- The discrete solver minimizes additive cost over finite alternatives. The search can prove optimality only for a complete supplied model. It cannot solve arbitrary nonlinear dynamics. A feasible incumbent survives a time limit.
- The router models rectangular obstacles in world millimetres. A route candidate covers centerlines only. It may miss feasible solutions or suggest a centerline that cannot accommodate real fittings. Check generated geometry, system topology, direction, slope and physical performance separately.
- The exact product checker expects a dedicated CSV or TSV with explicit units and matching item scope. It supports a total row but does not infer taxes, rounding policy or escalation. The selection checker reopens exported IDs and replays supplied constraints. It cannot validate the underlying catalogue independently.
- The private ledger tracks current checks. It may contain multiple checks for a requirement and misses unextracted requirements. Its counts are diagnostic. The ledger does not measure total task coverage.
- A still-unverified document is flagged for content review. No automated proof is claimed for narrative or drawing content. A checker probe tests the supplied numeric rule against a missing row, an incompatible unit and a threshold violation.
- The new solver and replay guidance is enabled by PLE_COUNCIL in submission.yaml. For an exact control use the original ASSURED commit because the numeric checker itself also changed.

## Acceptance and evaluation

The offline tests compare small design problems to exhaustive enumeration and compare direction-aware A* with Dijkstra on the same grid. Separate fixtures check thin walls, blocked endpoints, alternative ordering, unknown cases, stale evidence, masked cost errors and unchanged export bytes.

For a performance comparison, keep model, evaluator, time budget and concurrency fixed. Measure matched score changes and run failures, then repeat on tasks outside the selected difficult panel. Search markers are diagnostic only. They do not establish that a candidate was exported. Compare raw execution, independently replayed tables, missing evidence and time spent. Do not publish source extracts, ledger contents or deliverable data.
