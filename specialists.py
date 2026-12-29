"""Scoped independent checks for the thin builder. All inputs are supplied by the agent."""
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


# Each profile specifies how to construct, check and recover a solution.
PROFILES = {
    "electrical": (electrical, "Build a circuit schedule from governing cases and catalogue data. "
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
            "inside_diameter_mm","COP","cp_kJ_kg_K","darcy_factor"}
VECTOR = {"a_min_m","a_max_m","b_min_m","b_max_m"}


def select(route, brief):
    if os.getenv("PLE_SPECIALISTS") != "1":
        return ()
    choices = list(route.domains)
    if re.search(r"\b(?:unit rates?|bill of quantities|line items?|cost estimate|engineer.s estimate)\b",brief,re.I):
        choices.insert(0,"estimate")
    if route.mode == "geometry" and "bim" not in choices:
        choices.insert(0,"bim")
    for domain,pattern in (("bim",r"quantity takeoff|device takeoff|equipment schedule"),
                           ("electrical",r"photovoltaic|solar pv|pv array"),
                           ("hydraulic",r"pipe flow|open channel|weir|culvert")):
        if domain not in choices and re.search(r"\b(?:"+pattern+r")\b",brief,re.I):
            choices.append(domain)
    return tuple(d for d in choices if os.getenv("PLE_SPECIALIST_"+d.upper(),"1")=="1")[:2]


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
        if key in VECTOR:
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
    value = quantity * unit_rate
    return dict(recomputed=value, difference=stated_total-value,
                reconciliation_margin=tolerance-abs(stated_total-value))


PROFILES["estimate"] = (estimate,
    "Reconcile measured quantities and unit rates to each extended amount. Account for "
    "rounding, inclusions and exclusions. Reconcile subtotal, markup, tax and grand total.")


class Review:
    """One bounded challenge per builder. A valid calculation is still only advisory."""
    def __init__(self, domains):
        self.domains = tuple(domains)
        self.results = {}
        self.prompted = False

    def record(self, domain, result):
        values = json.loads(result)
        risk = (any("margin" in k and isinstance(v, (int, float)) and v < 0
                    for k, v in values.items()) or values.get("inspect_geometry", False)
                or values.get("interval", "within") != "within")
        self.results[domain] = "review" if risk else "computed"

    def challenge(self, time_left):
        if not self.domains or self.prompted or time_left is None or time_left < 180:
            return ""
        pending = [d for d in self.domains if d not in self.results]
        risk = [d for d,v in self.results.items() if v=="review"]
        if not pending and not risk:
            return ""
        self.prompted = True
        note = []
        if risk:
            note.append("Reconcile the flagged result for "+", ".join(risk)+
                        " against the latest export. Recompute after any change.")
        if pending:
            note.append("For each applicable governing case call "+
                        ", ".join("check_"+d for d in pending)+
                        " using verified source values and units. If a formula is unsuitable or inputs "
                        "are unavailable, call skip_crosscheck with the reason. Never guess inputs.")
        return ("Independent review before finishing. "+" ".join(note)+
                " Check actual delivered values. Correct confirmed errors only. Keep internal "
                "reasoning out of deliverables, then provide the requested final answer.")
