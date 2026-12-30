# IFC4 routing and verification

This optional scratch module is installed with the Council geometry tools when
PLE_COUNCIL and PLE_IFC_ROUTE are enabled. The submitted harness enables both.
The builder chooses whether to invoke the module. The existing IFC geometry
screen still checks declared models and dry-run script outputs independently.

## Use with a clean source

1. Read the task, current revision and governing dimensions. Identify permitted
   coordinate ranges, the storey, service sizes, minimum clearances, bend radii,
   connection requirements and allowed modifications. Never derive a limit
   from an illustrative model.
2. Call `ifc_route.inspect_scene(source)` to obtain represented obstacle boxes,
   placed distribution port coordinates and storey IDs. World coordinates are
   engineering coordinates in mm after IFC placements, without a map projection.
3. Supply a clean IFC4 source with a length unit and one Body subcontext.
   The source should contain the fixed scene. Existing represented elements are
   obstacles, including previously routed services. Supply provisional routes
   separately via initial, keyed by route ID. Each value is a list of XYZ points.
   Use a new output path in scratch and keep the original deliverable until
   all checks, including task-specific checks, have passed.
4. Pass storey GUID, bounds (low and high XYZ), bend_cost in equivalent mm,
   and routes to `route(source,output,spec,initial=draft)`. Each run needs an
   id, kind (pipe, duct or tray), start, end, bend centerline radius, clearance,
   and either outside diameter or width and height. Use total external envelope
   dimensions including insulation where required. Pass numbers in mm.
5. Inspect status, rejected candidate count, paths, element IDs, port count and
   open boundary count. An UNKNOWN result leaves output unchanged. Malformed
   or unsupported input may raise an exception. Never submit a stale file
   after a failed attempt.
6. Check flow directions, equipment connections, performance, support and
   access, fire separations and all required classifications independently.
   If the task requires a Python generator, `ifc_route.standalone()` returns
   the routing and IFC source together. Append task-specific command line
   parsing, source-derived scenario logic and explicit failure handling.
   Run the script from a clean working directory, including changed inputs.
   The script still requires NumPy and IfcOpenShell.

## What the checks establish

The planner reserves space for other runs and searches alternative orders,
directions and bend penalties. It first tries to retain verified draft paths
while replacing failed paths. It can then replan all requested paths from the
clean scene. Retention preserves centerlines, not previously assigned GUIDs.
The writer trims segments to tangent elbows, creates nested port pairs, links
internal joints and assigns the chain to a distribution system and storey.

Before replacement, replay reopens the STEP file, measures bounding boxes,
checks port position and direction, graph links, endpoints, system membership,
storey, unchanged obstacle envelopes, clearance and bounds. IfcOpenShell checks
schema attributes before atomic replacement. VERIFIED_SCOPE covers only these
checks against the supplied model. A model can still violate project rules.
Only aggregate counts and status are sent to the harness log.

For declared IFC outputs and ZIP members up to the evidence reader's 16 MiB
limit, compile_source_check accepts selectors in the where field. Use
port_x/GUID, port_y/GUID, port_z/GUID, connected_gap/GUID/GUID or
box_clearance/GUID/GUID. Values are measured in mm. The last selector only
supports lower bounds on suitable polygonal or rectangular extrusions. An
insufficient bounding-box separation is inconclusive. Rebind after changing
GUIDs. These observations need a real IFC file, not Python source text.

## Limits

Independent point-to-point runs have two intentional open boundaries per run.
An equipment port coordinate alone does not attach a service to equipment.
The helper does not synthesize equipment penetrations, branches, slopes,
supports, or manufacturer-specific fittings. Rectangular ducts and cable trays
are horizontal with faceted bends. Circular pipes and ducts support orthogonal
3D routing. Solids represent envelopes, not fabricated walls.
Bounding boxes can overblock openings and rotated objects. Existing curved
objects are tessellated. Unrepresented elements have no measurable body.
The geometry screen and task-specific checks remain necessary. Limits include
64 runs, 2,048 obstacle boxes, 256 vertices per run and 1,024 total vertices
for a final candidate. Search time bounds do not include a hard interrupt
inside native IFC operations. Failure is not proof of physical infeasibility.
