"""Bounded IFC4 orthogonal routing. All public dimensions in engineering world mm.
See IFC_ROUTING.md. This constructs candidates for explicit, independent runs.
"""
import itertools
import math
import os
from pathlib import Path
import tempfile

import ifcopenshell as ifc
import ifcopenshell.geom
from ifcopenshell.util import placement, unit
import numpy as np

EPS = .01
KINDS = {"pipe":"Pipe", "duct":"Duct", "tray":"CableCarrier"}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def scalar(x):
    require(type(x) in (int,float) and math.isfinite(x) and abs(x)<=1e9,"invalid dimension")
    return float(x)


def xyz(p):
    require(isinstance(p,list) and len(p)==3,"expected XYZ")
    return np.array([scalar(x) for x in p])


def scale(m):
    require(m.schema=="IFC4" and len(m.by_type("IfcProject"))==1 and
            unit.get_project_unit(m,"LENGTHUNIT"),"need one IFC4 project with length units")
    return unit.calculate_unit_scale(m)*1000.


def bbox(e):
    settings=ifc.geom.settings()
    settings.set("use-world-coords",True)
    settings.set("mesher-angular-deflection",.1)
    shape=ifc.geom.create_shape(settings,e)
    v=np.array(shape.geometry.verts).reshape(-1,3)*1000.
    require(len(v)>=4 and np.isfinite(v).all(),"unmeasured body")
    return np.array([v.min(0),v.max(0)])


def obstacles(m):
    result={}
    for e in m.by_type("IfcElement"):
        if e.is_a("IfcFeatureElementSubtraction") or not e.Representation:
            continue
        require(e.GlobalId not in result,"duplicate obstacle")
        box=bbox(e)
        result[e.GlobalId]=box
        require(len(result)<=2048,"obstacle limit")
    return result


def pose(port,mm):
    require(port.ObjectPlacement and port.ObjectPlacement.is_a("IfcLocalPlacement"),"unknown port pose")
    matrix=placement.get_local_placement(port.ObjectPlacement)
    return matrix[:3,3]*mm,matrix[:3,2]


def inspect_scene(source):
    m=ifc.open(str(source))
    mm=scale(m)
    return dict(obstacles={k:b.tolist() for k,b in obstacles(m).items()},
                ports={p.GlobalId:pose(p,mm)[0].tolist() for p in m.by_type("IfcDistributionPort")
                       if p.ObjectPlacement},storeys=[s.GlobalId for s in m.by_type("IfcBuildingStorey")])


def terminal(m,r,side,mm,original):
    """An explicit terminal is a pre-existing, uniquely owned world-space interface."""
    key=side+"_port"
    if key not in r:
        return None
    gid=r[key]
    require(isinstance(gid,str) and len(gid)==22,"invalid terminal GUID")
    matches=[p for p in m.by_type("IfcDistributionPort") if p.GlobalId==gid]
    require(len(matches)==1,"unknown or ambiguous terminal")
    port=matches[0]
    owners=[rel.RelatingObject for rel in port.Nests]
    owners.extend(rel.RelatedElement for rel in port.ContainedIn)
    require(len(owners)==1 and owners[0].is_a("IfcDistributionElement"),"unknown terminal owner")
    owner=owners[0]
    require(owner.GlobalId in original,"terminal needs measurable source owner")
    flow="SOURCE" if side=="start" else "SINK"
    require(port.FlowDirection in (flow,"SOURCEANDSINK"),"incompatible terminal flow")
    types={"pipe":("PIPE",),"duct":("DUCT",),"tray":("CABLECARRIER","CABLE")}
    require(port.PredefinedType in (None,"NOTDEFINED",*types[r["kind"]]),"incompatible terminal type")
    for kind,cls in KINDS.items():
        if owner.is_a("Ifc"+cls+"Segment") or owner.is_a("Ifc"+cls+"Fitting"):
            require(kind==r["kind"],"incompatible terminal owner")
    point,normal=pose(port,mm)
    direction=np.rint(normal)
    require(np.linalg.norm(normal-direction)<1e-6 and np.count_nonzero(direction)==1,
            "only orthogonal terminal axes supported")
    q=xyz(r[side])
    require(np.linalg.norm(q-point)<EPS,"terminal does not match declared coordinate")
    box=original[owner.GlobalId]
    axis=int(np.argmax(abs(direction)))
    face=box[int(direction[axis]>0),axis]
    require(np.all(q>=box[0]-EPS) and np.all(q<=box[1]+EPS) and abs(q[axis]-face)<EPS,
            "terminal must lie on outward face of measured owner envelope")
    return port,owner.GlobalId,direction


def terminals(m,r,mm,original,free=False):
    endpoints={}
    for side in ("start","end"):
        info=terminal(m,r,side,mm,original)
        if info is None:
            continue
        port,owner,direction=info
        if free:
            require(not port.ConnectedTo and not port.ConnectedFrom,"terminal already connected")
        endpoints[side]=info
    if len(endpoints)==2:
        a,b=[v[0] for v in endpoints.values()]
        require(endpoints["start"][1]!=endpoints["end"][1],"self connection")
        systems={p.SystemType for p in (a,b) if p.SystemType not in (None,"NOTDEFINED")}
        require(len(systems)<=1,"incompatible terminal systems")
    return endpoints


def join_leads(paths,lead_points):
    """Restore straight stubs. Replay checks these against all surrounding solids."""
    result={}
    for k,path in paths.items():
        points=list(path)
        leads=lead_points.get(k,{})
        if "start" in leads: points.insert(0,leads["start"])
        if "end" in leads: points.append(leads["end"])
        merged=[]
        for p in points:
            if len(merged)>=2 and np.array_equal(np.sign(xyz(merged[-1])-xyz(merged[-2])),
                                                  np.sign(xyz(p)-xyz(merged[-1]))):
                merged.pop()
            merged.append(p)
        result[k]=merged
    return result


def size(r):
    require(set(r)<=set("id kind start end start_port end_port diameter width height bend clearance".split()),"unknown route field")
    require(r["kind"] in KINDS and isinstance(r["id"],str) and 0<len(r["id"])<=80,"invalid route")
    if "diameter" in r:
        require(r["kind"]!="tray" and not {"width","height"}.intersection(r),"invalid section")
        w=h=scalar(r["diameter"])
    else:
        require(r["kind"]!="pipe","pipe requires outside diameter")
        w,h=scalar(r["width"]),scalar(r["height"])
        require(r["start"][2]==r["end"][2],"rectangular runs require equal elevations")
    require(min(w,h)>2*EPS and scalar(r["bend"])>w/2 and scalar(r["clearance"])>=0,"invalid section or bend")
    return w,h


def pieces(r,path):
    """Return straight and tangent bend primitives with explicit end normals."""
    w,h=size(r)
    pts=list(map(xyz,path))
    require(2<=len(pts)<=256 and np.array_equal(pts[0],xyz(r["start"])) and
            np.array_equal(pts[-1],xyz(r["end"])),"wrong route endpoints")
    R=r["bend"]
    dirs=[]
    for a,b in zip(pts,pts[1:]):
        d=b-a
        require(np.count_nonzero(d)==1 and ("diameter" in r or d[2]==0),"unsupported direction")
        dirs.append(np.sign(d))
    for i,u in enumerate(dirs):
        a=pts[i]+(R*u if i else 0)
        b=pts[i+1]-(R*u if i+1<len(dirs) else 0)
        require((b-a)@u>EPS,"insufficient straight length for bends")
        yield a,b,u,u,None
        if i+1<len(dirs):
            v=dirs[i+1]
            require(u@v==0,"invalid bend")
            yield b,pts[i+1]+R*v,u,v,b+R*v


def entity(m,kind,**kw):
    return m.create_entity("Ifc"+kind,GlobalId=ifc.guid.new(),**kw)


def point(m,p):
    return m.createIfcCartesianPoint(tuple(map(float,p)))


def axes(m,p,z):
    x=np.eye(3)[np.argmin(abs(z))]
    return m.createIfcAxis2Placement3D(point(m,p),m.createIfcDirection(tuple(map(float,z))),
                                      m.createIfcDirection(tuple(map(float,x))))


def solid(m,r,p,mm):
    a,b,u,v,c=p
    w,h=size(r)
    if "diameter" in r:
        if c is None:
            curve=m.createIfcPolyline([point(m,a/mm),point(m,b/mm)])
        else:
            mid=c+(u-v)*r["bend"]/math.sqrt(2)
            coords=m.createIfcCartesianPointList3D((np.array([a,mid,b])/mm).tolist())
            curve=m.createIfcIndexedPolyCurve(coords,[m.createIfcArcIndex((1,2,3))],False)
        return "AdvancedSweptSolid",m.createIfcSweptDiskSolid(curve,w/(2*mm))
    # Horizontal rectangular extrusion with a faceted annular elbow.
    z=np.array([0.,0.,1.])
    if c is None:
        t=np.cross(z,u)*w/2
        poly=[a-t,b-t,b+t,a+t]
    else:
        poly=[]
        for radius,angles in [(r["bend"]+w/2,range(25)),(r["bend"]-w/2,reversed(range(25)))]:
            for j in angles:
                theta=j*math.pi/48
                poly.append(c+radius*(math.sin(theta)*u-math.cos(theta)*v))
    line=m.createIfcPolyline([point(m,q[:2]/mm) for q in poly+[poly[0]]])
    profile=m.createIfcArbitraryClosedProfileDef("AREA",None,line)
    origin=axes(m,[0,0,(a[2]-h/2)/mm],z)
    return "SweptSolid",m.createIfcExtrudedAreaSolid(profile,origin,m.createIfcDirection((0.,0.,1.)),h/mm)


def build(m,storey,r,path):
    mm=scale(m)
    contexts=[c for c in m.by_type("IfcGeometricRepresentationSubContext") if c.ContextIdentifier=="Body"]
    require(len(contexts)==1 and storey.is_a("IfcBuildingStorey"),"need unique Body context and storey")
    elements=[]
    previous=m.by_guid(r["start_port"]) if "start_port" in r else None
    for i,p in enumerate(pieces(r,path)):
        a,b,u,v,c=p
        typ,obj=solid(m,r,p,mm)
        rep=m.createIfcShapeRepresentation(contexts[0],"Body",typ,[obj])
        origin=m.createIfcLocalPlacement(None,axes(m,[0,0,0],np.array([0,0,1])))
        e=entity(m,KINDS[r["kind"]]+("Segment" if c is None else "Fitting"),
                 Name=r["id"]+"-"+str(i),ObjectPlacement=origin,
                 Representation=m.createIfcProductDefinitionShape(None,None,[rep]),
                 PredefinedType="BEND" if c is not None else ("CABLETRAYSEGMENT" if r["kind"]=="tray" else "RIGIDSEGMENT"))
        ports=[entity(m,"DistributionPort",FlowDirection=flow,
                      ObjectPlacement=m.createIfcLocalPlacement(origin,axes(m,q/mm,d)))
               for flow,q,d in [("SINK",a,-u),("SOURCE",b,v)]]
        entity(m,"RelNests",RelatingObject=e,RelatedObjects=ports)
        if previous is not None:
            entity(m,"RelConnectsPorts",RelatingPort=previous,RelatedPort=ports[0])
        previous=ports[1]
        elements.append(e)
    if "end_port" in r:
        entity(m,"RelConnectsPorts",RelatingPort=previous,RelatedPort=m.by_guid(r["end_port"]))
    entity(m,"RelContainedInSpatialStructure",RelatedElements=elements,RelatingStructure=storey)
    system=entity(m,"DistributionSystem",Name=r["id"])
    entity(m,"RelAssignsToGroup",RelatedObjects=elements,RelatingGroup=system)
    return [e.GlobalId for e in elements]


def distance(a,b):
    return np.linalg.norm(np.maximum(0,np.maximum(a[0]-b[1],b[0]-a[1])))


def verify_network(path,pairs):
    """Follow actual directed connections through single-inlet fittings or segments.

    Pairs are independently required equipment GUIDs. Mixed-inlet branches and ambiguous
    flow are unsupported. No assumptions about unrelated building systems.
    """
    m=ifc.open(str(path))
    require(isinstance(pairs,list) and 0<len(pairs)<=64,"expected terminal pairs")
    ports={}
    for p in m.by_type("IfcDistributionPort"):
        require(p.GlobalId not in ports,"duplicate port identity")
        ports[p.GlobalId]=p
    def owner(p):
        items=[rel.RelatingObject for rel in p.Nests]+[rel.RelatedElement for rel in p.ContainedIn]
        require(len(items)==1 and items[0].is_a("IfcDistributionElement"),"ambiguous port owner")
        return items[0]

    mm=scale(m)
    required=set()
    for pair in pairs:
        require(isinstance(pair,(list,tuple)) and len(pair)==2 and
                all(isinstance(x,str) and x in ports for x in pair),"missing endpoint")
        require(tuple(pair) not in required,"duplicate pair")
        required.add(tuple(pair))
        start,end=map(ports.get,pair)
        require(owner(start)!=owner(end),"self connection")
        # Follow only single-inlet fittings. Never infer internal crossings in equipment.
        stack=[start]
        visited=set()
        reached=False
        while stack:
            p=stack.pop()
            require(p not in visited and p.FlowDirection in ("SOURCE","SOURCEANDSINK")
                    and len(p.ConnectedTo)==1 and not p.ConnectedFrom,"broken or shared source")
            visited.add(p)
            link=p.ConnectedTo[0]
            q=link.RelatedPort
            require(q and q.is_a("IfcDistributionPort") and q.FlowDirection in ("SINK","SOURCEANDSINK")
                    and len(q.ConnectedFrom)==1 and not q.ConnectedTo,"broken or shared sink")
            element=owner(q)
            require(owner(p)!=element and not link.RealizingElement,"unsupported joint")
            require(np.linalg.norm(pose(p,mm)[0]-pose(q,mm)[0])<=2.0,"joint separation exceeds 2 mm")
            if q==end:
                reached=True
                continue
            if not (element.is_a("IfcFlowSegment") or element.is_a("IfcFlowFitting")):
                continue
            ps=[x for rel in element.IsNestedBy for x in rel.RelatedObjects if x.is_a("IfcDistributionPort")]
            require(q in ps and q.FlowDirection=="SINK" and 2<=len(ps)<=16 and
                    (len(ps)==2 or element.is_a("IfcFlowFitting")),"unknown branch or orphan")
            for other in ps:
                if other==q: continue
                require(owner(other)==element and other.FlowDirection=="SOURCE","ambiguous direction")
                stack.append(other)
        require(reached,"required sink unreachable")
    return len(pairs)


def replay(output,spec,paths,ids,original):
    """Remeasure physical world geometry and connections after STEP serialization."""
    m=ifc.open(str(output))
    mm=scale(m)
    bounds=np.array(list(map(xyz,spec["bounds"])))
    names=[r["id"] for r in spec["routes"]]
    require(len(set(names))==len(names)>0 and set(ids)==set(paths)==set(names),"route coverage")
    observed=obstacles(m)
    added=list(itertools.chain.from_iterable(ids.values()))
    require(len(added)==len(set(added)) and not set(added).intersection(original) and
            set(observed)==set(original).union(added),"unexpected geometry scope")
    for gid,box in original.items():
        require(np.allclose(observed[gid],box,atol=EPS,rtol=0),"existing geometry changed")
    used=[]
    attached=set()
    for r in spec["routes"]:
        k=r["id"]
        cl=scalar(r["clearance"])
        shapes=list(pieces(r,paths[k]))
        require(len(shapes)==len(ids[k]),"missing pieces")
        w,h=size(r)
        ends=terminals(m,r,mm,original)
        chain=[]
        for i,(gid,(a,b,u,v,c)) in enumerate(zip(ids[k],shapes)):
            e=m.by_guid(gid)
            require(e.is_a()=="Ifc"+KINDS[r["kind"]]+("Segment" if c is None else "Fitting"),"wrong class")
            require(any(rel.RelatingGroup.is_a("IfcDistributionSystem") and rel.RelatingGroup.Name==k
                        for rel in e.HasAssignments if rel.is_a("IfcRelAssignsToGroup")),"wrong system")
            require(len(e.ContainedInStructure)==1 and e.ContainedInStructure[0].RelatingStructure.GlobalId==spec["storey"],"wrong storey")
            ps=[q for rel in e.IsNestedBy for q in rel.RelatedObjects if q.is_a("IfcDistributionPort")]
            require(len(ps)==2,"missing ports")
            for port,q,d,flow in zip(ps,[a,b],[-u,v],["SINK","SOURCE"]):
                pos,normal=pose(port,mm)
                require(port.FlowDirection==flow and np.linalg.norm(pos-q)<EPS and
                        np.linalg.norm(normal-d)<1e-6,"port pose or flow")
            chain.extend(ps)
            box=observed[gid]
            rad=np.array([w,w,h])/2
            spans=[rad*(1-abs(u)),rad*(1-abs(v))]
            envelope=np.array([np.minimum(a-spans[0],b-spans[1]),np.maximum(a+spans[0],b+spans[1])])
            require(np.allclose(box,envelope,rtol=0,atol=max(.1,w*.002)),"section or placement mismatch")
            # Check against the union with the ideal bounds so tessellation
            # cannot shrink a new circular section through a clearance limit.
            box=np.array([np.minimum(box[0],envelope[0]),np.maximum(box[1],envelope[1])])
            require(np.all(box[0]>=bounds[0]+cl-1e-6) and np.all(box[1]<=bounds[1]-cl+1e-6),"outside bounds")
            contacts=set()
            for side,index,d in (("start",0,u),("end",len(shapes)-1,-v)):
                if side in ends and i==index:
                    terminal_port,owner,direction=ends[side]
                    require(np.array_equal(d,direction),"terminal departure angle")
                    # The attached straight runs outward from the supporting face.
                    # No other piece gets an exemption from the owner clearance.
                    require(c is None and distance(box,original[owner])<=EPS,"terminal contact")
                    contacts.add(owner)
            for old,other in original.items():
                if old in contacts: continue
                require(distance(box,other)>0 and distance(box,other)>=cl-1e-6,"obstacle clearance")
            for name,index,other,gap in used:
                if name==k and i==index+1: continue
                delta=distance(box,other)
                require(delta>0 and delta>=max(gap,cl)-1e-6,"route clearance")
            used.append((k,i,box,cl))
        for j,port in enumerate(chain):
            links=list(port.ConnectedTo)+list(port.ConnectedFrom)
            if j in (0,len(chain)-1):
                side="start" if j==0 else "end"
                if side not in ends:
                    require(not links,"unexpected terminal link")
                    continue
                external=ends[side][0]
                require(external.GlobalId not in attached,"reused terminal")
                attached.add(external.GlobalId)
                a,b=(external,port) if j==0 else (port,external)
                require(len(links)==1 and links[0].RelatingPort==a and links[0].RelatedPort==b and
                        not links[0].RealizingElement and
                        len(external.ConnectedTo)+len(external.ConnectedFrom)==1,"broken external connection")
            else:
                require(len(links)==1 and links[0].RelatingPort==chain[j if j%2 else j-1] and
                        links[0].RelatedPort==chain[j+1 if j%2 else j],"broken connection")
    pairs=spec.get("required_pairs")
    if pairs is None:
        pairs=[[r["start_port"],r["end_port"]] for r in spec["routes"] if "start_port" in r and "end_port" in r]
    verified=verify_network(output,pairs) if pairs or "required_pairs" in spec else 0
    return dict(verified_pairs=verified,routes=len(names),pieces=len(used),ports=2*len(used),boundary_ports=2*len(names)-len(attached),attached_ports=len(attached))


def route(source,output,spec,*,seconds=15,initial=None):
    """Repair supplied centerlines or search afresh. Only replace output after verification."""
    import route_search
    import time
    require(Path(source).resolve()!=Path(output).resolve(),"never overwrite source")
    require(0<scalar(seconds)<=120,"time limit")
    deadline=time.monotonic()+seconds
    require(set(spec)-{"required_pairs"}=={"storey","bounds","routes","bend_cost"},"invalid routing spec")
    if "required_pairs" in spec:
        requested=spec["required_pairs"]
        actual=[[r.get("start_port"),r.get("end_port")] for r in spec["routes"]]
        require(isinstance(requested,list) and requested and all(isinstance(x,list) and len(x)==2
                and all(isinstance(y,str) for y in x) for x in actual+requested)
                and sorted(actual)==sorted(requested),"required connection scope")
    base=ifc.open(str(source))
    scale(base)
    original=obstacles(base)
    boxes=[(np.array([np.floor(b[0]*1e6),np.ceil(b[1]*1e6)])/1e6).tolist() for b in original.values()]
    lines=[]
    lead_points={}
    reserved=set()
    mm=scale(base)
    for r in spec["routes"]:
        w,h=size(r)
        lines.append(dict(id=r["id"],start=r["start"],end=r["end"],radius=max(w,h)/2,
                          clearance=r["clearance"],horizontal="diameter" not in r))
        ends=terminals(base,r,mm,original,free=True)
        leads=lead_points[r["id"]]={}
        for side,(port,owner,direction) in ends.items():
            require(port.GlobalId not in reserved,"reused terminal")
            reserved.add(port.GlobalId)
            leads[side]=r[side]
            lead=math.ceil(max(w,h)/2+r["clearance"]+r["bend"]+1)
            lines[-1][side]=(xyz(r[side])+direction*lead).tolist()
        if ends and lines[-1]["start"]==lines[-1]["end"]:
            # Avoid a collapsed search even for a short, direct interface.
            k=next(iter(ends))
            lines[-1][k]=(xyz(lines[-1][k])+ends[k][2]).tolist()
    require(len(set(x["id"] for x in lines))==len(lines) and 1<=len(lines)<=64,"invalid route count")
    failures=[]
    def attempt(paths):
        require(sum(len(points) for points in paths.values())<=1024,"route complexity limit")
        m=ifc.open(str(source))
        ids={r["id"]:build(m,m.by_guid(spec["storey"]),r,paths[r["id"]]) for r in spec["routes"]}
        with tempfile.TemporaryDirectory(dir=Path(output).parent) as folder:
            candidate=Path(folder)/"model.ifc"
            m.write(str(candidate))
            counts=replay(candidate,spec,paths,ids,original)
            import ifcopenshell.validate as validator
            logger=validator.json_logger()
            validator.validate(str(candidate),logger)
            require(not logger.statements,"IFC schema validation found issues")
            os.replace(candidate,output)
        return dict(status="VERIFIED_SCOPE",paths=paths,ids=ids,**counts,rejected=len(failures))
    if reserved and all(np.count_nonzero(xyz(r["start"])-xyz(r["end"]))==1 for r in spec["routes"]):
        try: return attempt({r["id"]:[r["start"],r["end"]] for r in spec["routes"]})
        except (ValueError,RuntimeError,KeyError) as exc: failures.append(str(exc)[:120])
    if initial is not None:
        require(isinstance(initial,dict) and set(initial)<=set(x["id"] for x in lines)
                and all(isinstance(v,list) for v in initial.values()),"invalid initial paths")
        try: return attempt(initial)
        except (ValueError,RuntimeError,KeyError) as exc: failures.append(str(exc)[:120])
    # Preserve verified independent runs while repairing a failed draft.
    # Only fall back to whole-scene search if the reserved space blocks recovery.
    fixed={}
    extra=[]
    if initial and len(lines)>1:
        with tempfile.TemporaryDirectory(dir=Path(output).parent) as temp:
            partial=Path(temp)/"partial.ifc"
            for r in spec["routes"]:
                if time.monotonic()>=deadline: break
                k=r["id"]
                if k not in initial: continue
                try:
                    model=ifc.open(str(source))
                    subset=[t for t in spec["routes"] if t["id"] in fixed or t["id"]==k]
                    proposed={**fixed,k:initial[k]}
                    ids={t["id"]:build(model,model.by_guid(spec["storey"]),t,proposed[t["id"]]) for t in subset}
                    model.write(str(partial))
                    replay(partial,dict({k:v for k,v in spec.items() if k!="required_pairs"},routes=subset),proposed,ids,original)
                    measured=obstacles(ifc.open(str(partial)))
                    for gid in ids[k]:
                        box=measured[gid]
                        extra.append([np.floor(box[0]-r["clearance"]).tolist(),np.ceil(box[1]+r["clearance"]).tolist()])
                    fixed=proposed
                except (KeyError,ValueError,RuntimeError):
                    continue
        pending=[x for x in lines if x["id"] not in fixed]
        if fixed and pending and time.monotonic()<deadline:
            local=route_search.solve(spec["bounds"],boxes+extra,pending,bend_cost=spec["bend_cost"],
                                     seconds=max(0,min(deadline-time.monotonic(),seconds/4)),gap=1.,alternatives=4)
            for candidate in local["candidates"]:
                try:
                    return dict(attempt({**fixed,**join_leads(candidate["routes"],lead_points)}),preserved=len(fixed))
                except (ValueError,RuntimeError,KeyError) as exc: failures.append(str(exc)[:120])
    for padding in (0,1,2):
        left=deadline-time.monotonic()
        if left<=0: break
        runs=[dict(line,radius=round(line["radius"]+padding*r["bend"],6))
              for line,r in zip(lines,spec["routes"])]
        result=route_search.solve(spec["bounds"],boxes,runs,bend_cost=spec["bend_cost"],
                                  seconds=min(left,seconds/3),gap=1.,alternatives=4,node_limit=80000)
        if not result["candidates"]: failures.append(result["reason"])
        for candidate in result["candidates"]:
            if time.monotonic()>deadline: break
            try: return attempt(join_leads(candidate["routes"],lead_points))
            except (ValueError,RuntimeError,KeyError) as exc: failures.append(str(exc)[:120])
    return dict(status="UNKNOWN",rejected=len(failures),reasons=failures[:6])


def standalone():
    """Return dependency-inlined Python source. Caller must add task-specific entry point."""
    search=Path(__file__).with_name("route_search.py").read_text().split("\n_search_impl = solve")[0]
    writer=Path(__file__).read_text().split("\ndef standalone(")[0]
    return search+"\n"+writer.replace("    import route_search\n","").replace("route_search.solve(","solve(")+"\n"


def preflight():
    """Use the installed interpreter and native mesher on a disposable IFC4 elbow."""
    import ifcopenshell.validate
    import route_search
    require(callable(route_search.solve), "missing candidate search")
    m=ifc.file(schema="IFC4")
    units=m.createIfcUnitAssignment([m.createIfcSIUnit(None,"LENGTHUNIT","MILLI","METRE")])
    ctx=m.createIfcGeometricRepresentationContext(None,"Model",3,1e-5,
                                                 axes(m,[0,0,0],np.array([0,0,1])))
    m.createIfcGeometricRepresentationSubContext("Body","Model",None,None,None,None,ctx,None,"MODEL_VIEW")
    entity(m,"Project",Name="Preflight",RepresentationContexts=[ctx],UnitsInContext=units)
    storey=entity(m,"BuildingStorey",Name="Test")
    r=dict(id="probe",kind="pipe",start=[100,100,100],end=[900,900,100],
           bend=100,diameter=60,clearance=5)
    spec=dict(storey=storey.GlobalId,bounds=[[0,0,0],[1000,1000,200]],routes=[r])
    path=[r["start"],[900,100,100],r["end"]]
    ids=build(m,storey,r,path)
    with tempfile.TemporaryDirectory() as folder:
        out=Path(folder)/"probe.ifc"
        m.write(str(out))
        counts=replay(out,spec,{"probe":path},{"probe":ids},{})
        require(counts["pieces"]==3 and counts["ports"]==6,"incomplete probe")
        logger=ifcopenshell.validate.json_logger()
        ifcopenshell.validate.validate(str(out),logger)
        require(not logger.statements,"invalid probe")
