"""Scoped independent checks for the thin builder. All inputs are supplied by the agent."""
from collections import Counter
from decimal import Decimal
import inspect
import json
import math
import os
import re


def electrical(load_A, protection_A, tabulated_A, derating_factor,
               drop_mV_per_A_m, one_way_m, nominal_V, limit_pct):
    """Steady state. Use circuit-specific drop coefficient already including phase/return effects."""
    if derating_factor > 1:
        raise ValueError("expected a reduction factor <= 1")
    capacity = tabulated_A * derating_factor
    drop = drop_mV_per_A_m * load_A * one_way_m / 1000
    return dict(available_A=capacity, load_margin_A=protection_A-load_A,
                protection_margin_A=capacity-protection_A, drop_V=drop,
                drop_margin_percentage_points=limit_pct-100*drop/nominal_V)


def structural(span_m, uniform_kN_m, point_kN, point_from_left_m, resistance_kNm):
    """Simply supported beam, full uniform load plus one downward point load on a common design basis."""
    L,w,p,a = span_m,uniform_kN_m,point_kN,point_from_left_m
    if a > L:
        raise ValueError("load outside span")
    left = w*L/2 + p*(L-a)/L
    right = w*L/2 + p*a/L
    points = [0,a,L]
    if w:
        points += [max(0,min(L,x)) for x in (left/w,(left-p)/w)]
    moment = max(left*x-w*x*x/2-p*max(0,x-a) for x in points)
    return dict(left_kN=left,right_kN=right,peak_kNm=moment,
                bending_margin_kNm=resistance_kNm-moment)


def geotechnical(service_kN, area_m2, allowable_kPa, thickness_m, stress_increment_kPa,
                 constrained_modulus_MPa, other_settlement_mm, limit_mm):
    """Uniform bearing and one-dimensional linear layer compression. Match net/gross basis."""
    q = service_kN/area_m2
    layer = thickness_m*stress_increment_kPa/constrained_modulus_MPa
    return dict(pressure_kPa=q,bearing_margin_kPa=allowable_kPa-q,layer_mm=layer,
                total_mm=layer+other_settlement_mm,settlement_margin_mm=limit_mm-layer-other_settlement_mm)


def hydraulic(flow_L_s, inside_diameter_mm, length_m, darcy_factor, sum_K,
              static_rise_m, available_head_m):
    """Full circular pipe, steady incompressible flow. Darcy factor, not Fanning. Rise may be signed."""
    d = inside_diameter_mm/1000
    v = flow_L_s/1000/(math.pi*d*d/4)
    loss = (darcy_factor*length_m/d+sum_K)*v*v/(2*9.80665)
    return dict(velocity_m_s=v,loss_m=loss,required_head_m=loss+static_rise_m,
                head_margin_m=available_head_m-loss-static_rise_m)


def thermal(mass_kg_s, cp_kJ_kg_K, abs_delta_K, capacity_kW, hours, COP):
    """Single phase constant sensible duty at constant COP. Hours are equivalent full load hours."""
    duty = mass_kg_s*cp_kJ_kg_K*abs_delta_K
    return dict(duty_kW=duty,capacity_margin_kW=capacity_kW-duty,
                electric_kWh=duty*hours/COP)


def fire(measured, absolute_uncertainty, limit, direction):
    """One inclusive numeric criterion, identical units. Use only if interval comparison is appropriate."""
    if direction not in ("minimum","maximum"):
        raise ValueError("direction must be minimum or maximum")
    margin = (measured-limit) if direction == "minimum" else (limit-measured)
    u = absolute_uncertainty
    return dict(worst_margin=margin-u,best_margin=margin+u,
                interval="within" if margin>=u else "outside" if margin < -u else "indeterminate")


def bim(a_min_m, a_max_m, b_min_m, b_max_m, required_gap_m):
    """World-space axis-aligned boxes in metres. Overlap flags a candidate only; verify real solids."""
    if any(lo>hi for low,high in ((a_min_m,a_max_m),(b_min_m,b_max_m)) for lo,hi in zip(low,high)):
        raise ValueError("reversed box")
    gap = math.hypot(*(max(0,l-y,x-h) for l,h,x,y in zip(a_min_m,a_max_m,b_min_m,b_max_m)))
    return dict(box_distance_m=gap,box_margin_m=gap-required_gap_m,
                inspect_geometry=(gap==0 or gap<required_gap_m))


def cfd(width_m, height_m, pressure_gradient_Pa_m, viscosity_Pa_s, density_kg_m3):
    """Mesh-refined steady fully developed rectangular laminar duct CFD; no 3D or turbulence."""
    from engineering_solvers import cfd_duct
    return cfd_duct(dict(width_m=width_m,height_m=height_m,
                        pressure_gradient_Pa_m=pressure_gradient_Pa_m,
                        viscosity_Pa_s=viscosity_Pa_s,density_kg_m3=density_kg_m3))


# Each profile specifies how to construct, check and recover a solution.
PROFILES = {
    "cfd": (cfd, "Use source-derived fluid properties, geometry and boundary conditions. "
        "Check mesh sensitivity, conservation and physical assumptions. The duct CFD calculator "
        "only covers fully developed laminar rectangular flow. For LES use run_engineering_model with les_mesh when available. Use an appropriate independent method for other regimes."),
    "electrical": (electrical, "From source schedules derive all circuit IDs independently. Reopen exported schedule. "
        "Run check_cable_schedule for matching steady-state cases in batches or use an independent script "
        "on the export. Recompute duct-bank grouping, conductor temperatures and upstream loading after "
        "each selection. Use check_electrical for a spot check. "
        "Filter conductor and protective-device pairs. Recheck fault protection and voltage at the far end. "
        "On a violation resize and retest all shared upstream limits."),
    "structural": (structural, "Draw the load path and enumerate load combinations. Envelope reactions, "
        "moment, shear and service deflection separately. Reconcile joint forces after section changes."),
    "geotechnical": (geotechnical, "Map borehole depths to foundation level and groundwater. Integrate "
        "stress changes layer by layer. Separate immediate and time-dependent settlement. Recompute "
        "differential movement after changing any footprint."),
    "hydraulic": (hydraulic, "Sketch nodes and operating cases. Balance continuity before losses. "
        "Use rating curves or routing for open channels, never a full-pipe check. Recheck limiting "
        "velocity, available head and downstream capacity after each change."),
    "thermal": (thermal, "Set the control volume, reconcile heat gains and rejected duty. Separate design "
        "peak from seasonal bins. Reconcile operating hours, tariffs and discount basis after resizing."),
    "fire": (fire, "Map each criterion to its governing edition, test configuration, observation and "
        "exception. Separate missing evidence from failure. Trace every disposition to a record and "
        "revisit all claims affected by a revision."),
    "bim": (bim, "Normalize placements, units and instance identities. Reconcile counts by level and type "
        "with the source schedule. Use bounding boxes for screening, then inspect solids. Reopen exports "
        "and reconcile missing or duplicated objects after edits."),
}
SIGNED = {"static_rise_m","measured","limit"}
POSITIVE = {"nominal_V","derating_factor","span_m","area_m2","constrained_modulus_MPa",
            "inside_diameter_mm","COP","cp_kJ_kg_K","darcy_factor","width_m","height_m",
            "pressure_gradient_Pa_m","viscosity_Pa_s","density_kg_m3"}
VECTOR = {"a_min_m","a_max_m","b_min_m","b_max_m"}


def select(route, brief):
    if os.getenv("PLE_SPECIALISTS") != "1":
        return ()
    choices = list(route.domains)
    if re.search(r"\b(?:large[ -]eddy simulation|les|wall units|cfd|computational fluid dynamics|laminar duct)\b",brief,re.I):
        choices = ["cfd"] + [d for d in choices if d != "cfd"]
    normalized = re.sub(r"[-_]+"," ",brief.lower())
    if re.search(r"\b(?:ampacity|derating|voltage drop|cable siz(?:e|ing)|wire schedule)\b", normalized):
        choices = ["electrical"] + [d for d in choices if d != "electrical"]
    # A structural drawing change is often a multi-document revision audit, not a beam.
    corrections = re.search(r"\b(?:corrections?|redlines?|addenda|addendum|review comments?|change orders?|change requests?|revision log|comment resolution)\b",normalized)
    if re.search(r"\b(?:unit rates?|bill of quantities|line items?|cost estimate|engineer.s estimate)\b",normalized,re.I):
        choices.insert(0,"estimate")
    if route.mode == "geometry" and "bim" not in choices:
        choices.insert(1 if choices and choices[0] in ("electrical","estimate") else 0,"bim")
    if corrections:
        choices.insert(0,"revisions")
    for domain,pattern in (("bim",r"quantity takeoff|device takeoff|equipment schedule"),
                           ("electrical",r"photovoltaic|solar pv|pv array"),
                           ("hydraulic",r"pipe flow|open channel|weir|culvert")):
        if domain not in choices and re.search(r"\b(?:"+pattern+r")\b",brief,re.I):
            choices.append(domain)
    return tuple(d for d in choices if os.getenv("PLE_SPECIALIST_"+d.upper(),"1")=="1")[:(4 if os.getenv("PLE_ENGINEERING_EXEC")=="1" else 2)]


def guide(domains):
    if not domains:
        return ""
    return ("\nUse the following procedures only where applicable. Retrieve governing inputs and units "
            "from sources. Use check_<domain> for an independent cross-check of a governing case only "
            "when its assumptions hold. Negative margins indicate a shortfall. Do not invent missing "
            "inputs. Compare results against the reopened deliverable and bind supported output checks. "
            "Before finishing use each applicable check or skip_crosscheck with the reason. Reconcile shared inputs across disciplines.\n" +
            "\n".join(d+": "+PROFILES[d][1] for d in domains))


def definition(tool, domain):
    fn = PROFILES[domain][0]
    fields = {}
    for key in inspect.signature(fn).parameters:
        if key in ("required_ids", "verified_ids"):
            schema = dict(type="array",maxItems=500,items=dict(type="string",maxLength=120))
        elif key in VECTOR:
            schema = dict(type="array",minItems=3,maxItems=3,items=dict(type="number"))
        elif key == "direction":
            schema = dict(type="string",enum=["minimum","maximum"])
        else:
            schema = dict(type="number")
        fields[key] = schema
    return tool("check_"+domain,fn.__doc__+" Advisory only. Input units are in field names.",
                list(fields),**fields)


def run(domain, args):
    fn = PROFILES[domain][0]
    if not isinstance(args,dict) or set(args)!=set(inspect.signature(fn).parameters):
        raise ValueError("supply exactly the named inputs")
    if domain == "revisions":
        return json.dumps(revisions(**args))
    for key,value in args.items():
        if key=="direction":
            continue
        if key in VECTOR and (not isinstance(value,list) or len(value)!=3):
            raise ValueError("expected three coordinates")
        for x in (value if key in VECTOR else [value]):
            if type(x) not in (float,int) or not math.isfinite(x):
                raise ValueError("expected finite numbers")
            if key not in VECTOR and key not in SIGNED and (x<0 or (x==0 and key in POSITIVE)):
                raise ValueError("invalid magnitude for "+key)
    return json.dumps(fn(**args),allow_nan=False)


def estimate(quantity, unit_rate, stated_total, tolerance):
    """A single nonnegative line item, same currency and quantity basis, no extra tax or markup."""
    # Do currency comparisons before conversion back to JSON numbers.
    value = Decimal(str(quantity)) * Decimal(str(unit_rate))
    delta = Decimal(str(stated_total)) - value
    return dict(recomputed=float(value), difference=float(delta),
                reconciliation_margin=float(Decimal(str(tolerance))-abs(delta)))


PROFILES["estimate"] = (estimate,
    "Rebuild quantities from source measures. Compare every unit and extension, including missing "
    "or duplicated scope. Use check_estimate_total with source IDs, reopened line amounts and "
    "independently computed adjustments, or equivalent file checks. Account for "
    "rounding, inclusions and exclusions. Reconcile subtotal, markup, tax and grand total.")


def _ids(values, required=False):
    if (not isinstance(values,list) or len(values)>500 or (required and not values)
            or any(not isinstance(x,str) or not x.strip() or len(x)>120 for x in values)):
        raise ValueError("expected at most 500 nonblank IDs; required list cannot be empty")
    return [x.strip() for x in values]


def revisions(required_ids, verified_ids):
    """Match source obligations to checked export evidence using exact composite IDs. Empty verified list allowed."""
    required = _ids(required_ids, True)
    if len(set(required)) != len(required):
        raise ValueError("disambiguate source IDs by package / revision / clause / item")
    observed = Counter(_ids(verified_ids))
    missing = sorted(set(required)-observed.keys())
    extra = sorted(observed.keys()-set(required))
    duplicates = sorted(k for k,v in observed.items() if v>1)
    return dict(required_count=len(required), matched_once=sum(observed[x]==1 for x in required),
                missing=missing[:12], unexpected=extra[:12], duplicate=duplicates[:12],
                discrepancies=len(missing)+len(extra)+len(duplicates))


PROFILES["revisions"] = (revisions,
    "Build one ID per applicable source obligation, including package, revision, clause and item. "
    "Trace changes through dependent quantities, affected sheets and both sides of interfaces. "
    "Reopen each issued file. Count an ID as verified only after comparing the actual revised field "
    "with the source and checking unchanged scope. Use check_revisions to identify gaps and duplicates. "
    "Never count a register entry alone as proof. Log unresolved conflicts separately.")


BATCH = {"electrical":"check_cable_schedule","estimate":"check_estimate_total"}


def batch_tool(tool,domain):
    fields = {k:dict(type="number") for k in inspect.signature(PROFILES[domain][0]).parameters}
    fields["id"] = dict(type="string",maxLength=120)
    args = dict(
        required_ids=dict(type="array",minItems=1,maxItems=100,items=dict(type="string",maxLength=120)),
        rows=dict(type="array",maxItems=100,items=dict(type="object",properties=fields,
                                                      required=list(fields),additionalProperties=False)))
    if domain == "estimate":
        args.update({k:dict(type="number") for k in ("signed_adjustments","grand_total","total_tolerance")})
    prompt = ("Independent source IDs vs reopened rows, one batch up to 100 items. "
              "Use source units and compare only like bases. Advisory. " + PROFILES[domain][0].__doc__)
    if domain == "estimate":
        prompt += (" Sum stated line totals plus independently computed signed adjustments once. "
                   "Use batch subtotal for partial schedules, grand total only for the full list.")
    return tool(BATCH[domain],prompt,list(args),**args)


def batch(domain,args):
    """Check the complete supplied batch. No claim that model inputs cover the source."""
    fields = {"required_ids","rows"}
    if domain == "estimate":
        fields.update(("signed_adjustments","grand_total","total_tolerance"))
    if domain not in BATCH or not isinstance(args,dict) or set(args)!=fields:
        raise ValueError("supply exactly the named inputs")
    rows = args["rows"]
    expected = _ids(args["required_ids"],True)
    if (not isinstance(rows,list) or len(rows)>100 or len(expected)>100
            or any(not isinstance(row,dict) for row in rows)):
        raise ValueError("supply a batch of up to 100 rows and corresponding source IDs")
    result = revisions(expected,[r.get("id") for r in rows])
    failed = []
    total = Decimal(0)
    for row in rows:
        values = json.loads(run(domain,{k:v for k,v in row.items() if k!="id"}))
        violations = [k for k,v in values.items() if "margin" in k and v<0]
        if violations:
            failed.append((row["id"],violations))
        if domain=="estimate":
            total += Decimal(str(row["stated_total"]))
    result.update(violations=failed[:12], failed_rows=len(failed))
    if domain=="estimate":
        for key in ("signed_adjustments","grand_total","total_tolerance"):
            v = args[key]
            if type(v) not in (int,float) or not math.isfinite(v) or (key=="total_tolerance" and v<0):
                raise ValueError("invalid "+key)
        diff = Decimal(str(args["grand_total"])) - total - Decimal(str(args["signed_adjustments"]))
        result.update(stated_subtotal=str(total), total_difference=str(diff),
                      total_mismatch=abs(diff)>Decimal(str(args["total_tolerance"])))
    return json.dumps(result,allow_nan=False)


class Review:
    """One challenge and at most one follow-up per builder, including all resumes."""
    def __init__(self, domains):
        self.domains = tuple(domains)
        self.results = {}
        self.prompted = False
        self.followed_up = False

    def record(self, domain, result):
        values = json.loads(result)
        risk = (values.get("status","converged") != "converged" or values.get("discrepancies") or values.get("failed_rows") or values.get("total_mismatch")
                or any("margin" in k and isinstance(v, (int, float)) and v < 0
                    for k, v in values.items()) or values.get("inspect_geometry", False)
                or values.get("interval", "within") != "within")
        # A good spot check on another item must not suppress the first challenge.
        if risk or self.prompted or self.results.get(domain) != "review":
            self.results[domain] = "review" if risk else "computed"

    def challenge(self, time_left):
        if not self.domains or self.followed_up or time_left is None or time_left < 180:
            return ""
        pending = [d for d in self.domains if d not in self.results]
        risk = [d for d,v in self.results.items() if v=="review"]
        if self.prompted:
            if not pending or time_left < 420:
                return ""
            self.followed_up = True
            return ("Last independent check. Still unverified: "+", ".join(pending)+". "
                    "Use a relevant check on reopened results or record skip_crosscheck for each "
                    "unavailable formula and verify with an independent source-to-output comparison "
                    "where possible. Do not guess inputs or delay delivery. Then finish.")
        if not pending and not risk:
            return ""
        self.prompted = True
        note = []
        if risk:
            note.append("Reconcile the flagged result for "+", ".join(risk)+
                        " against the latest export. Recompute after any change.")
        if pending:
            note.append("For each applicable governing case call "+
                        ", ".join("check_"+d+(" or "+BATCH[d] if d in BATCH else "") for d in pending)+
                        " using verified source values and units. If a formula is unsuitable or inputs "
                        "are unavailable, call skip_crosscheck with the reason. Never guess inputs.")
        return ("Independent review before finishing. "+" ".join(note)+
                " Check actual delivered values. Correct confirmed errors only. Keep internal "
                "reasoning out of deliverables, then provide the requested final answer.")
