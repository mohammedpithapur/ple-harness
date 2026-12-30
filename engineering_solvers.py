"""Bounded deterministic engineering solvers, SI units throughout; no external dependencies.

Screening models, not code-compliance certification. Inputs must come from the task.
"""
import math
import re
import itertools
import copy
import time


class Unsolved(ValueError):
    """No trustworthy numerical result; never interpret as infeasible."""


def num(x, *, positive=False, nonnegative=False):
    if type(x) not in (int, float) or not math.isfinite(x) or abs(x)>1e16:
        raise ValueError("expected bounded finite number")
    if positive and x<=0 or nonnegative and x<0:
        raise ValueError("invalid magnitude")
    return float(x)


def fields(obj, required, optional=()):
    if not isinstance(obj,dict) or not set(required)<=obj.keys()<=set(required)|set(optional):
        raise ValueError("missing or unexpected model fields")


def indexed(rows, limit):
    if not isinstance(rows,list) or not 1<=len(rows)<=limit:
        raise ValueError("invalid model size")
    out={}
    for row in rows:
        if not isinstance(row,dict) or not isinstance(row.get("id"),str) or not 1<=len(row["id"])<=80 or row["id"] in out:
            raise ValueError("expected unique IDs")
        out[row["id"]]=row
    return out


def solve_linear(A,b):
    """Scaled partial-pivot Gaussian elimination; reject singular/ill-conditioned systems."""
    n=len(b)
    a=[list(row)+[rhs] for row,rhs in zip(A,b)]
    scales=[max(map(abs,row[:-1]),default=0) for row in a]
    if any(s==0 for s in scales):
        raise Unsolved("singular system")
    for i in range(n):
        j=max(range(i,n),key=lambda k:abs(a[k][i])/scales[k])
        if abs(a[j][i])<=1e-12*scales[j]:
            raise Unsolved("singular or ill-conditioned system")
        a[i],a[j]=a[j],a[i]
        scales[i],scales[j]=scales[j],scales[i]
        for j in range(i+1,n):
            f=a[j][i]/a[i][i]
            for k in range(i+1,n+1):
                a[j][k]-=f*a[i][k]
            a[j][i]=0
    x=[0.]*n
    for i in range(n-1,-1,-1):
        x[i]=(a[i][-1]-sum(a[i][j]*x[j] for j in range(i+1,n)))/a[i][i]
    if any(not math.isfinite(v) for v in x):
        raise Unsolved("nonfinite solution")
    return x


def mv(A,x):
    return [sum(a*b for a,b in zip(row,x)) for row in A]


def transpose(a):
    return list(map(list,zip(*a)))


def mm(a,b):
    return [[sum(x*y for x,y in zip(r,c)) for c in transpose(b)] for r in a]


def frame(model):
    """Linear-elastic 2D rigid-jointed Euler-Bernoulli frame, small displacement.

    Nodes: x_m,y_m, restraint=[ux,uy,rz] booleans, load=[Fx_N,Fy_N,M_Nm].
    Members: start,end,E_Pa,A_m2,I_m4, optional q_N_m (signed local y UDL).
    Returns signed local end actions, axial/shear/moment envelopes, nodes and reactions.
    Does not include releases, P-delta, local buckling, nonlinearities or design code checks.
    """
    fields(model,["nodes","members"])
    nodes=indexed(model["nodes"],32)
    members=indexed(model["members"],80)
    ids=list(nodes); index={k:3*i for i,k in enumerate(ids)}
    n=3*len(ids); K=[[0.]*n for _ in range(n)]; F=[0.]*n; free=[]
    coords={}
    for key,row in nodes.items():
        fields(row,["id","x_m","y_m","restraint","load"])
        coords[key]=[num(row["x_m"]),num(row["y_m"])]
        restr=row["restraint"]; load=row["load"]
        if not isinstance(restr,list) or len(restr)!=3 or any(type(x)!=bool for x in restr) or not isinstance(load,list) or len(load)!=3:
            raise ValueError("expected three restraints and nodal loads")
        for i,(r,l) in enumerate(zip(restr,load)):
            k=index[key]+i; F[k]=num(l)
            if not r: free.append(k)
    parts={}
    for key,row in members.items():
        fields(row,["id","start","end","E_Pa","A_m2","I_m4"],["q_N_m","section_modulus_m3","axial_resistance_N","shear_resistance_N","moment_resistance_Nm"])
        a,b=row["start"],row["end"]
        if a not in nodes or b not in nodes or a==b: raise ValueError("invalid endpoints")
        x,y=coords[a]; X,Y=coords[b]; L=math.hypot(X-x,Y-y)
        if L<1e-8: raise ValueError("zero-length member")
        c,s=(X-x)/L,(Y-y)/L
        E=num(row["E_Pa"],positive=True); A=num(row["A_m2"],positive=True); I=num(row["I_m4"],positive=True)
        h=E*A/L; d=12*E*I/L**3; e=6*E*I/L**2; f=4*E*I/L; g=f/2
        k=[[h,0,0,-h,0,0],[0,d,e,0,-d,e],[0,e,f,0,-e,g],
           [-h,0,0,h,0,0],[0,-d,-e,0,d,-e],[0,e,g,0,-e,f]]
        T=[[c,s,0,0,0,0],[-s,c,0,0,0,0],[0,0,1,0,0,0],
           [0,0,0,c,s,0],[0,0,0,-s,c,0],[0,0,0,0,0,1]]
        TT=transpose(T); kg=mm(mm(TT,k),T)
        q=num(row.get("q_N_m",0))
        equivalent=[0,q*L/2,q*L*L/12,0,q*L/2,-q*L*L/12]
        load=mv(TT,equivalent)
        ix=list(range(index[a],index[a]+3))+list(range(index[b],index[b]+3))
        for i,Ix in enumerate(ix):
            F[Ix]+=load[i]
            for j,Jx in enumerate(ix): K[Ix][Jx]+=kg[i][j]
        parts[key]=(ix,k,T,equivalent,L,q,E,I,A,row)
    U=[0.]*n
    if free:
        sol=solve_linear([[K[i][j] for j in free] for i in free],[F[i] for i in free])
        for i,u in zip(free,sol): U[i]=u
    R=[a-b for a,b in zip(mv(K,U),F)]
    residual=max((abs(R[i]) for i in free),default=0)
    if residual>1e-7*max(1,max(map(abs,F))): raise Unsolved("equilibrium residual exceeds tolerance")
    results={}
    for key,(ix,k,T,load,L,q,E,I,A,row) in parts.items():
        local=mv(T,[U[i] for i in ix])
        action=[a-b for a,b in zip(mv(k,local),load)]
        # Internal bending: M(x)=-M_a+V_a*x+q*x²/2, extrema at zero shear.
        xs=[0,L]
        if q and 0<-action[1]/q<L: xs.append(-action[1]/q)
        moments=[-action[2]+action[1]*x+q*x*x/2 for x in xs]
        # Exact beam field for constant section with a uniform transverse load.
        # Derivative roots partitioned at the stationary points of the cubic.
        _,v0,t0,_,v1,t1=local
        p0=v0; p1=L*t0; p2=-3*v0-2*L*t0+3*v1-L*t1
        p3=2*v0+L*t0-2*v1+L*t1
        bubble=q*L**4/(24*E*I)
        p2+=bubble; p3-=2*bubble; p4=bubble
        def dv(t): return p1+2*p2*t+3*p3*t*t+4*p4*t*t*t
        critical=[0.,1.]
        qa,qb,qc=12*p4,6*p3,2*p2
        if qa:
            discriminant=qb*qb-4*qa*qc
            if discriminant>=0:
                critical.extend(x for x in ((-qb-math.sqrt(discriminant))/(2*qa),
                                             (-qb+math.sqrt(discriminant))/(2*qa)) if 0<x<1)
        elif qb and 0<-qc/qb<1: critical.append(-qc/qb)
        critical=sorted(set(critical))
        roots=list(critical)
        for lo,hi in zip(critical,critical[1:]):
            if dv(lo)*dv(hi)<0:
                sign=dv(lo)>0
                for _ in range(50):
                    mid=(lo+hi)/2
                    if (dv(mid)>0)==sign: lo=mid
                    else: hi=mid
                roots.append((lo+hi)/2)
        disp=max(abs(p0+p1*t+p2*t*t+p3*t**3+p4*t**4) for t in roots)
        r=dict(axial_N=-action[0],max_abs_shear_N=max(abs(action[1]),abs(action[4])),
               max_abs_moment_Nm=max(map(abs,moments)),end_actions=action,
               axial_stress_Pa=-action[0]/A,max_abs_local_transverse_m=disp)
        if "section_modulus_m3" in row:
            r["max_abs_bending_stress_Pa"]=r["max_abs_moment_Nm"]/num(row["section_modulus_m3"],positive=True)
        for capacity,demand,margin in (
            ("axial_resistance_N","axial_N","axial_margin_N"),
            ("shear_resistance_N","max_abs_shear_N","shear_margin_N"),
            ("moment_resistance_Nm","max_abs_moment_Nm","moment_margin_Nm")):
            if capacity in row:
                r[margin]=num(row[capacity],positive=True)-abs(r[demand])
        results[key]=r
    nd={key:dict(ux_m=U[i],uy_m=U[i+1],rz_rad=U[i+2],rx_N=R[i],ry_N=R[i+1],moment_Nm=R[i+2])
        for key,i in index.items()}
    return dict(status="converged",nodes=nd,members=results,free_residual=residual,
                max_nodal_translation_m=max(math.hypot(v["ux_m"],v["uy_m"]) for v in nd.values()))


def hydraulic_network(model):
    """Steady full-pipe network; fixed Darcy factors, minor losses, fixed head boosts.

    Nodes specify exactly one of head_m (total head) or demand_m3_s (positive withdrawal).
    Optional elevation_m gives pressure head. Pipes specify diameter_m,length_m,darcy_factor,
    sum_K, optional boost_m in directed start→end orientation (constant, not a pump curve).
    Solves nonlinear loop and junction balance; not transient, open-channel or pressure-driven demand.
    """
    fields(model,["nodes","pipes"])
    nodes=indexed(model["nodes"],40); pipes=indexed(model["pipes"],100)
    fixed={}; demand={}; elev={}
    for key,row in nodes.items():
        fields(row,["id"],["head_m","demand_m3_s","elevation_m"])
        if ("head_m" in row)==("demand_m3_s" in row): raise ValueError("one boundary condition per node")
        if "head_m" in row: fixed[key]=num(row["head_m"])
        else: demand[key]=num(row["demand_m3_s"])
        if "elevation_m" in row: elev[key]=num(row["elevation_m"])
    if not fixed: raise ValueError("at least one fixed head required")
    edges={}; adj={k:set() for k in nodes}
    for key,row in pipes.items():
        fields(row,["id","start","end","diameter_m","length_m","darcy_factor","sum_K"],["boost_m"])
        a,b=row["start"],row["end"]
        if a not in nodes or b not in nodes or a==b: raise ValueError("invalid pipe endpoints")
        d=num(row["diameter_m"],positive=True); L=num(row["length_m"],positive=True)
        f=num(row["darcy_factor"],positive=True); k=num(row["sum_K"],nonnegative=True)
        area=math.pi*d*d/4; r=(f*L/d+k)/(2*9.80665*area*area)
        edges[key]=(a,b,r,area,num(row.get("boost_m",0)))
        adj[a].add(b); adj[b].add(a)
    reached=set(fixed); todo=list(fixed)
    while todo:
        for v in adj[todo.pop()]-reached: reached.add(v); todo.append(v)
    if reached!=set(nodes): raise ValueError("network component without head boundary")
    unknown=list(demand); ix={k:i for i,k in enumerate(unknown)}
    H=dict(fixed,**{k:sum(fixed.values())/len(fixed) for k in unknown})
    def evaluate(h,jac=False):
        bal={k:demand.get(k,0.) for k in nodes}; flows={}; J=[[0.]*len(ix) for _ in ix]
        for key,(a,b,r,area,boost) in edges.items():
            delta=h[a]-h[b]+boost
            q=math.copysign(math.sqrt(abs(delta)/r),delta)
            flows[key]=q; bal[a]+=q; bal[b]-=q
            if jac:
                slope=1/(2*math.sqrt(r*max(abs(delta),1e-10)))
                for u,v in ((a,b),(b,a)):
                    if u in ix:
                        i=ix[u]; J[i][i]+=slope
                        if v in ix: J[i][ix[v]]-=slope
        return bal,flows,J
    tol=1e-9+1e-7*max((abs(x) for x in demand.values()),default=0)
    for iteration in range(100):
        bal,Q,J=evaluate(H,True); residual=max((abs(bal[k]) for k in unknown),default=0)
        if residual<=tol: break
        step=solve_linear(J,[-bal[k] for k in unknown])
        for j in range(32):
            factor=2.**-j; trial=dict(H)
            for k,v in zip(unknown,step): trial[k]+=factor*v
            bb,_,_=evaluate(trial)
            if max(abs(bb[k]) for k in unknown)<residual:
                H=trial; break
        else: raise Unsolved("network line search stalled")
    else: raise Unsolved("network continuity did not converge")
    return dict(status="converged",iterations=iteration,continuity_residual_m3_s=residual,
                nodes={k:dict(head_m=v,**({"pressure_head_m":v-elev[k]} if k in elev else {}),
                              net_supply_m3_s=bal[k] if k in fixed else -demand[k]) for k,v in H.items()},
                pipes={k:dict(flow_m3_s=Q[k],velocity_m_s=Q[k]/a,head_loss_m=r*Q[k]*abs(Q[k]))
                       for k,(_,__,r,a,___) in edges.items()})


def _duct_grid(width,height,gradient,mu,n):
    # Streamwise momentum: -mu Laplacian(u)=pressure gradient; zero wall velocity.
    # Dirichlet grid nodes including all walls, Gauss-Seidel/SOR.
    nx=ny=n; dx=width/nx; dy=height/ny
    ax=1/dx**2; ay=1/dy**2; diag=2*(ax+ay); forcing=gradient/mu
    u=[[0.]*(ny+1) for _ in range(nx+1)]
    omega=2/(1+math.sin(math.pi/n)); norm=max(abs(forcing),1e-30)
    for it in range(2400):
        for i in range(1,nx):
            for j in range(1,ny):
                new=(ax*(u[i-1][j]+u[i+1][j])+ay*(u[i][j-1]+u[i][j+1])+forcing)/diag
                u[i][j]+=omega*(new-u[i][j])
        if it%10==0:
            residual=max(abs(diag*u[i][j]-ax*(u[i-1][j]+u[i+1][j])-ay*(u[i][j-1]+u[i][j+1])-forcing)
                         for i in range(1,nx) for j in range(1,ny))/norm
            if residual<1e-7: break
    else: raise Unsolved("duct momentum solve did not converge")
    return sum(map(sum,u))*dx*dy,max(map(max,u)),residual


def cfd_duct(model):
    """Numerical CFD: steady, fully developed laminar Newtonian rectangular duct flow.

    Solves cross-sectional momentum on two meshes, reports refinement and Reynolds number.
    Not general 3D/transient/turbulent CFD; no inlet, bend, separation or free surface model.
    """
    fields(model,["width_m","height_m","pressure_gradient_Pa_m","viscosity_Pa_s","density_kg_m3"],["mesh","max_relative_grid_error"])
    w=num(model["width_m"],positive=True); h=num(model["height_m"],positive=True)
    g=num(model["pressure_gradient_Pa_m"],positive=True); mu=num(model["viscosity_Pa_s"],positive=True)
    rho=num(model["density_kg_m3"],positive=True); n=model.get("mesh",24)
    if type(n)!=int or not 8<=n<=36 or max(w/h,h/w)>20: raise ValueError("mesh or aspect ratio out of supported range")
    target=num(model.get("max_relative_grid_error",0.02),positive=True)
    coarse,_,_=_duct_grid(w,h,g,mu,n//2)
    flow,peak,residual=_duct_grid(w,h,g,mu,n)
    mean=flow/(w*h); re=rho*mean*(2*w*h/(w+h))/mu
    error=abs(flow-coarse)/abs(flow)
    status="converged" if error<=target and re<=2000 else "unknown"
    return dict(status=status,flow_m3_s=flow,mean_velocity_m_s=mean,peak_velocity_m_s=peak,
                reynolds=re,relative_grid_change=error,relative_momentum_residual=residual,
                coarse_flow_m3_s=coarse,mesh=n,laminar_screen=re<=2000)



def les_mesh(model):
    """Local LES resolution diagnostics. No turbulence prediction or default acceptance limits."""
    fields(model, ["dx_m","dy_m","dz_m","wall_distance_m","friction_velocity_m_s",
                   "kinematic_viscosity_m2_s"], ["resolved_tke_m2_s2","subgrid_tke_m2_s2"])
    dx,dy,dz,y,u,nu=(num(model[k], positive=True) for k in
                     ("dx_m","dy_m","dz_m","wall_distance_m","friction_velocity_m_s",
                      "kinematic_viscosity_m2_s"))
    scale=u/nu
    out=dict(status="converged",dx_plus=dx*scale,dy_plus=dy*scale,dz_plus=dz*scale,
             y_plus=y*scale,filter_width_m=(dx*dy*dz)**(1/3),
             aspect_ratio=max(dx,dy,dz)/min(dx,dy,dz))
    if "resolved_tke_m2_s2" in model or "subgrid_tke_m2_s2" in model:
        a=num(model.get("resolved_tke_m2_s2"),nonnegative=True)
        b=num(model.get("subgrid_tke_m2_s2"),nonnegative=True)
        if not a+b: raise ValueError("undefined resolved energy fraction")
        out["resolved_fraction"]=a/(a+b)
    for k,v in out.items():
        if k!="status": num(v)
    return out


SOLVERS={"les_mesh":les_mesh,"structural":frame,"hydraulic":hydraulic_network,"cfd":cfd_duct}


def pointer(obj,path):
    if not isinstance(path,str) or not path.startswith("/") or len(path)>240: raise ValueError("invalid JSON pointer")
    for part in path[1:].split("/"):
        if re.search(r"~(?![01])",part): raise ValueError("invalid pointer escape")
        if isinstance(obj,list) and not re.fullmatch(r"0|[1-9][0-9]*",part):
            raise ValueError("noncanonical array index")
        part=part.replace("~1","/").replace("~0","~")
        obj=obj[int(part)] if isinstance(obj,list) and part.isdigit() else obj[part]
    return obj


def vary(model,path,value):
    left,_,right=path.rpartition("/")
    parent=pointer(model,left) if left else model
    key=right.replace("~1","/").replace("~0","~")
    key=int(key) if isinstance(parent,list) and key.isdigit() else key
    num(parent[key]); parent[key]=num(value)


def shortfall(result):
    """Track physical margins separately from numerical convergence and file agreement."""
    if isinstance(result,dict):
        for k,v in result.items():
            if "margin" in k and type(v) in (int,float) and v<0:
                return True
            if k in ("shortfall","inspect_geometry") and v is True:
                return True
            if shortfall(v): return True
    elif isinstance(result,list):
        return any(shortfall(v) for v in result)
    return False


def sensitivity(domain,model,spec,deadline=None):
    """Deterministic one-at-a-time or full-factorial sweeps over explicit source-derived values."""
    fields(spec,["parameters","outputs","mode"])
    params=spec["parameters"]; outputs=spec["outputs"]; mode=spec["mode"]
    if not isinstance(params,list) or not 1<=len(params)<=8 or not isinstance(outputs,list) or not 1<=len(outputs)<=16 or mode not in ("one_at_a_time","factorial"):
        raise ValueError("invalid sweep")
    if any(not isinstance(p,str) for p in outputs) or len(set(outputs))!=len(outputs):
        raise ValueError("expected distinct output paths")
    definitions=[]; seen=set()
    for p in params:
        fields(p,["path","values"])
        path=p["path"]
        if path in seen: raise ValueError("duplicate parameter")
        seen.add(path); baseline=num(pointer(model,path))
        values=p["values"]
        if not isinstance(values,list) or not 1<=len(values)<=8: raise ValueError("invalid parameter levels")
        definitions.append((path,list(dict.fromkeys([baseline,*[num(v) for v in values]]))))
    cases=[("base",[])]
    if mode=="factorial":
        if math.prod(len(v) for _,v in definitions)>32: raise ValueError("factorial exceeds 32 cases")
        for combo in itertools.product(*(v for _,v in definitions)):
            changes=[(p,v) for (p,vs),v in zip(definitions,combo) if v!=vs[0]]
            if changes: cases.append((f"case{len(cases)}",changes))
    else:
        for path,values in definitions:
            for value in values[1:]:
                cases.append((f"case{len(cases)}",[(path,value)]))
        if len(cases)>32: raise ValueError("sweep exceeds 32 cases")
    if len(cases)<2: raise ValueError("no alternative scenario")
    result=[]; ranges={}
    for label,changes in cases:
        m=copy.deepcopy(model)
        for p,v in changes: vary(m,p,v)
        if deadline is not None and time.monotonic()>=deadline:
            result.append(dict(id=label,status="unknown",changes=changes)); continue
        try:
            r=SOLVERS[domain](m)
            if r["status"]!="converged": raise Unsolved("model outside scope or numerical tolerance")
            vals={p:num(pointer(r,p)) for p in outputs}
        except (ValueError,KeyError,TypeError,ArithmeticError,IndexError):
            result.append(dict(id=label,status="unknown",changes=changes)); continue
        result.append(dict(id=label,status="converged",changes=changes,outputs=vals,shortfall=shortfall(r)))
        for p,v in vals.items():
            if p not in ranges: ranges[p]=dict(min=v,max=v,min_case=label,max_case=label)
            if v<ranges[p]["min"]: ranges[p].update(min=v,min_case=label)
            if v>ranges[p]["max"]: ranges[p].update(max=v,max_case=label)
    return dict(status="converged" if all(r["status"]=="converged" for r in result) else "unknown",
                cases=result,ranges=ranges)
