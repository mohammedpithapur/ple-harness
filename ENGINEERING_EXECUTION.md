# Engineering execution upgrade

This experimental branch builds on Council28 (remote commit
`df5c99324092ab49c46565eb59f3bf33e8e24bf7`). Enable with
`PLE_ENGINEERING_EXEC=1` (set in the experimental submission). No new pip dependency.

## What changed

| Priority | Previous gap | Implementation |
| --- | --- | --- |
| P0 | Requirement-to-check translation | Source-locked compiler takes a simple, unqualified numeric clause from immutable inventory IDs and derives operator, exact threshold and unit. Agent maps a reviewed selector, not the acceptance threshold. Explicitly named JSON pointers and workbook cells also bind automatically. Existing table compiler, inventory conflicts, coverage and mutation replay remain in place. |
| P0 | Specialist execution | Candidate domains drive a mandatory controller-owned replay gate. Builder calculator calls queue bounded source-derived jobs on the controller; declarative scratch jobs can add export bindings or supply models without a tool call. Replay reads the exact requested CSV/TSV or JSON artifact or ZIP member, including explicit units. Logs distinguish executed, converged, replayed, failed, unknown and missing. |
| P1 | CFD | Dedicated tool/profile and finite-difference SOR solution of fully developed, steady Newtonian laminar rectangular duct momentum, coarse/fine mesh comparison and Reynolds screening; no arbitrary 3D CFD. |
| P1 | Structural numerical analysis | Small-displacement, linear-elastic 2D Euler–Bernoulli frame stiffness assembly with rigid nodes, support restraints, nodal forces/moments, uniform local transverse loads, reactions, axial/shear/bending envelopes, exact transverse displacement field and optional source-derived resistances. |
| P1 | Hydraulic networks | Damped Newton solution of conservation at prescribed-demand nodes with prescribed-head boundaries, directed flow including reversal, fixed Darcy friction and minor losses, and optional fixed head boost. Supports branched/parallel/looped systems and residual monitoring. |
| P1 | Scenario sensitivity | One-at-a-time and full-factorial sweeps over source-derived parameters and output pointers, baseline plus up to 31 variants, per-scenario convergence and governing min/max case. No automatic invention of ranges. |

## Operating contract

1. Reopen task requirements and governing documents. Do not treat inventory hits as automatically applicable.
2. Bind applicable direct constraints with `compile_source_check(source_id, selector)`.
   The immutable source provides the comparison. The model still owns correct item scope and selectors.
   An explicit lower comparison followed by an upper comparison in the same unit produces two checks atomically. Both must pass for compiled coverage. Other ranges, conditional clauses and ambiguous text need independent review.
3. Use `run_engineering_model` (JSON job string) or submit a list of declarative jobs in
   the existing private scratch work directory as `engineering_jobs.json`. Neither is a requested deliverable.
   Job schema: id, domain, source, revision, model, optional sweep, optional bindings.
   Existing single-case electrical, beam, individual pipe, soil, thermal and BIM checks also have legacy
   job adapters. Exact result metric units are required for export replay; only supported metrics qualify.
4. Build the requested output from the correct governing cases, then bind actual exported observations
   to computed result paths. The gate runs trusted solver code in isolated Python, never executes supplied
   check code, and never modifies the artifact. Duplicate IDs, missing rows, incorrect units, undeclared
   files, unsupported formats, invalid models or numerical nonconvergence remain unknown.
5. A numerical mismatch is a repair lead; confirm source model, precision and mapping before editing.
   Reopen repaired artifacts, rerun, and preserve the prior feasible draft. A final replay checks final
   bytes when time permits. Timeouts and missing model data are not a PASS and cannot certify infeasibility.
6. For a sweep, provide source-derived levels and output paths. Every case is executed automatically.
   To obtain the sensitivity replay marker, bind at least one relevant output for every case; this marker
   does not demonstrate every requested scenario output has been verified.

Limits: 32 frame nodes/80 members; 40 hydraulic nodes/100 pipes; CFD mesh 8–36 per side, two grids;
12 jobs, 32 scenarios per sweep, 32 export observations/job, bounded controller queue and gate time.
Solvers are not a substitute for engineering signoff. Structural buckling, nonlinear stability,
material code interaction, connection detailing, arbitrary CFD, turbulence, transient hydraulic
networks, pump curves, cavitation, water hammer, and open channels are not implemented. Spreadsheet
and narrative artifacts use the existing independent review and requirement mechanisms; new solver
export replay directly supports CSV/TSV/JSON, not formula recalc or CAD extraction.

## LES mesh assessment and review

Use domain `les_mesh` for local orthogonal mesh diagnostics. Provide dx_m, dy_m,
dz_m, wall_distance_m, friction_velocity_m_s and kinematic_viscosity_m2_s.
The first sample distance and full cell height are distinct. Wall-unit quantities
use the specified length times friction velocity divided by kinematic viscosity.
The volume-based filter width is the geometric mean of the three spacings.
Optional resolved and subgrid turbulent kinetic energies must use the same basis.
Their sum must be positive to compute the resolved fraction. Apply the source's
acceptance limits independently. This is not an LES flow solver.

The early check can return missing models to the builder once for up to 420 seconds
within the existing review budget. Missing evidence remains visible at subsequent gates.
A successful export replay means the numbers agree. An overloaded member or
negative margin in a swept case still triggers review, including when only displacement
was requested. Declared job source and revision labels still require independent review.
Numerical replay records domains computed and domains matched to exported values separately.
If two scratch jobs share an ID neither is accepted.

## Validation

Tests include closed-form cantilevers, simply supported UDL beam, rotation invariance, pipe head loss,
parallel and looped pipe networks, square-duct analytical series, mesh/flow regime checks, factorial
sweeps, unsupported models, source locked thresholds, export mutations, and isolated controller
gate replay without a tool call or scratch write. Run:

```sh
python -m pytest -q
```

Evaluate score impact separately with matched model, task set, time budget and concurrency. Report
coverage, actual solver executions, converged models, independently replayed observations, unresolved
applicability and confirmed repairs alongside task scores. Never infer better benchmark performance
from synthetic tests alone.
