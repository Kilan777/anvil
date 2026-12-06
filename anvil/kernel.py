"""Modeling kernel: bodies with persistent face names, and the solid operations built on OpenCascade.

Persistent naming
-----------------
Every face of every body carries a *name* string such as ``f3/side/l2`` (made by feature f3,
the side face swept from sketch line l2) or ``f7/fillet/0``.  Names survive later operations:
booleans, fillets, etc. report which input face became which output face and the name follows
it.  A face split in two gives two faces with the same name; references then use a geometric
signature to tell them apart.  Edges are named by the names of the faces that meet at them.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

import numpy as np
from OCP.BRep import BRep_Tool, BRep_Builder
from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse, BRepAlgoAPI_Cut, BRepAlgoAPI_Common, BRepAlgoAPI_Splitter, BRepAlgoAPI_Section
from OCP.BRepBuilderAPI import (BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeWire, BRepBuilderAPI_MakeEdge,
                                BRepBuilderAPI_Transform, BRepBuilderAPI_MakePolygon, BRepBuilderAPI_MakeSolid,
                                BRepBuilderAPI_Copy, BRepBuilderAPI_Sewing)
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet, BRepFilletAPI_MakeChamfer
from OCP.BRepOffsetAPI import (BRepOffsetAPI_MakeThickSolid, BRepOffsetAPI_MakePipeShell, BRepOffsetAPI_ThruSections,
                               BRepOffsetAPI_DraftAngle, BRepOffsetAPI_MakeOffset, BRepOffsetAPI_MakePipe)
from OCP.BRepPrimAPI import (BRepPrimAPI_MakePrism, BRepPrimAPI_MakeRevol, BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder,
                             BRepPrimAPI_MakeCone, BRepPrimAPI_MakeSphere)
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.BRepTools import BRepTools
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
from OCP.ShapeFix import ShapeFix_Shape, ShapeFix_Solid
from OCP.TopAbs import (TopAbs_FACE, TopAbs_EDGE, TopAbs_VERTEX, TopAbs_SOLID, TopAbs_REVERSED, TopAbs_SHELL,
                        TopAbs_COMPOUND, TopAbs_WIRE, TopAbs_IN, TopAbs_ON)
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS, TopoDS_Compound, TopoDS_Shape
from OCP.collections import (List_TopoDS_Shape,
                             IndexedDataMap_TopoDS_Shape_List_TopoDS_Shape_TopTools_ShapeMapHasher as _AncMap)
from OCP.gp import gp_Pnt, gp_Vec, gp_Dir, gp_Ax1, gp_Ax2, gp_Pln, gp_Circ
from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.GProp import GProp_GProps
from OCP.BRepGProp import BRepGProp
from OCP.BRepAdaptor import BRepAdaptor_Surface, BRepAdaptor_Curve
from OCP.BRepLProp import BRepLProp_SLProps
from OCP.GeomAbs import GeomAbs_Plane

from . import topo
from .geom import Plane, Axis, face_info, edge_info, vertex_point, bbox, v3, unit, gp_trsf, mass_props


PARALLEL_BOOLEANS = False     # small booleans are faster single-threaded (and steadier when the machine is busy)


class KernelError(Exception):
    pass


# --------------------------------------------------------------------------- bodies
@dataclass
class Body:
    id: str
    shape: object                       # TopoDS_Shape (one solid; or a shell/face for surface bodies)
    names: dict = field(default_factory=dict)   # hash(face) -> name
    name: str = ""
    created_by: str = ""
    kind: str = "solid"                 # solid | surface | curve | composite
    tags: dict = field(default_factory=dict)    # free-form (e.g. {"hardware": "M3 hex nut"})

    def faces(self):
        return topo.faces(self.shape)

    def edges(self):
        return topo.edges(self.shape)

    def vertices(self):
        return topo.vertices(self.shape)

    def face_name(self, face):
        return self.names.get(hash(face), "?")

    def with_shape(self, shape, names):
        return replace(self, shape=shape, names=names)

    def edge_faces(self):
        """edge hash -> [face, ...] adjacency."""
        m = _AncMap()
        TopExp.MapShapesAndAncestors_s(self.shape, TopAbs_EDGE, TopAbs_FACE, m)
        out = {}
        for i in range(1, m.Extent() + 1):
            out[hash(m.FindKey(i))] = [TopoDS.Face(f) for f in m.FindFromIndex(i)]
        return out

    def vertex_faces(self):
        m = _AncMap()
        TopExp.MapShapesAndAncestors_s(self.shape, TopAbs_VERTEX, TopAbs_FACE, m)
        out = {}
        for i in range(1, m.Extent() + 1):
            out[hash(m.FindKey(i))] = [TopoDS.Face(f) for f in m.FindFromIndex(i)]
        return out

    def edge_name(self, edge, ef=None):
        ef = ef or self.edge_faces()
        fs = ef.get(hash(edge), [])
        return sorted(self.face_name(f) for f in fs)


def compound(shapes):
    c = TopoDS_Compound()
    b = BRep_Builder()
    b.MakeCompound(c)
    for s in shapes:
        b.Add(c, s)
    return c


def solids_of(shape):
    return topo.solids(shape)


def is_valid(shape):
    try:
        return BRepCheck_Analyzer(shape).IsValid()
    except Exception:  # noqa: BLE001
        return False


def volume(shape):
    p = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, p)
    return p.Mass()


def face_area(shape):
    p = GProp_GProps()
    BRepGProp.SurfaceProperties_s(shape, p)
    return p.Mass()


def copy_shape(shape):
    return BRepBuilderAPI_Copy(shape).Shape()


# --------------------------------------------------------------------------- naming
def _sig_key(face):
    i = face_info(face)
    c = i["centroid"]
    return (i["type"], round(c[0], 5), round(c[1], 5), round(c[2], 5), round(i["area"], 5))


def name_new_faces(shape, names: dict, prefix: str):
    """Give every unnamed face of shape a name '<prefix>/<n>' in a deterministic (geometric) order."""
    unnamed = [f for f in topo.faces(shape) if hash(f) not in names]
    unnamed.sort(key=_sig_key)
    for n, f in enumerate(unnamed):
        names[hash(f)] = f"{prefix}/{n}"
    return names


def fresh_names(shape, prefix, role="face"):
    return name_new_faces(shape, {}, f"{prefix}/{role}")


class _Hist:
    """Uniform access to 'what happened to this sub-shape' for the different OCC builders."""

    def __init__(self, op):
        self.op = op
        self.h = None
        try:
            self.h = op.History()
        except Exception:  # noqa: BLE001
            self.h = None

    def modified(self, s):
        try:
            return list(self.h.Modified(s)) if self.h is not None else list(self.op.Modified(s))
        except Exception:  # noqa: BLE001
            return []

    def generated(self, s):
        try:
            return list(self.h.Generated(s)) if self.h is not None else list(self.op.Generated(s))
        except Exception:  # noqa: BLE001
            return []

    def deleted(self, s):
        try:
            return bool(self.h.IsRemoved(s)) if self.h is not None else bool(self.op.IsDeleted(s))
        except Exception:  # noqa: BLE001
            return False


def propagate(names_in: dict, input_faces: list, op, result_shape) -> dict:
    """Carry face names from the inputs of an operation onto its result."""
    hist = op if isinstance(op, _Hist) else _Hist(op)
    res = {hash(f) for f in topo.faces(result_shape)}
    out = {}
    for f in input_faces:
        h = hash(f)
        nm = names_in.get(h)
        if nm is None:
            continue
        mods = hist.modified(f)
        hit = False
        for m in mods:
            if hash(m) in res:
                out.setdefault(hash(m), nm)
                hit = True
        if not hit and h in res and not hist.deleted(f):
            out.setdefault(h, nm)
    return out


def _modified_names(names_in: dict, input_faces: list, mk, result_shape) -> dict:
    """Names for the result of a BRepBuilderAPI_ModifyShape builder (draft, transform): each face maps to one face."""
    res = {hash(f) for f in topo.faces(result_shape)}
    out = {}
    for f in input_faces:
        nm = names_in.get(hash(f))
        if nm is None:
            continue
        try:
            m = mk.ModifiedShape(f)
        except Exception:  # noqa: BLE001
            m = f
        if hash(m) in res:
            out.setdefault(hash(m), nm)
        elif hash(f) in res:
            out.setdefault(hash(f), nm)
    return out


def unify(shape, names: dict | None = None):
    """Merge coplanar / co-cylindrical neighbouring faces (what a CAD user expects after a union)."""
    try:
        u = ShapeUpgrade_UnifySameDomain(shape, True, True, False)
        u.SetLinearTolerance(1e-5)
        u.SetAngularTolerance(1e-6)
        u.Build()
        out = u.Shape()
    except Exception:  # noqa: BLE001
        return shape, names
    # OpenCascade occasionally breaks a shape here (e.g. sphere patches that meet at a pole): keep the original then
    try:
        v0, v1 = volume(shape), volume(out)
        if abs(v1 - v0) > 1e-6 * max(abs(v0), 1.0) or len(topo.solids(out)) != len(topo.solids(shape)) or not is_valid(out):
            return shape, names
    except Exception:  # noqa: BLE001
        return shape, names
    if names is None:
        return out, None
    h = u.History()
    res = {hash(f) for f in topo.faces(out)}
    new = {}
    for f in topo.faces(shape):
        nm = names.get(hash(f))
        if nm is None:
            continue
        mods = list(h.Modified(f))
        hit = False
        for m in mods:
            if hash(m) in res:
                # when several faces merge, keep the alphabetically-first (oldest feature) name
                cur = new.get(hash(m))
                if cur is None or _name_order(nm) < _name_order(cur):
                    new[hash(m)] = nm
                hit = True
        if not hit and hash(f) in res:
            new.setdefault(hash(f), nm)
    return out, new


def _name_order(nm: str):
    head = nm.split("/")[0]
    digits = "".join(ch for ch in head if ch.isdigit())
    return (int(digits) if digits else 0, nm)


# --------------------------------------------------------------------------- booleans
def _list(shapes):
    lst = List_TopoDS_Shape()
    for s in shapes:
        lst.Append(s)
    return lst


def _bool(kind, targets, tools, fuzzy=1e-6):
    cls = {"fuse": BRepAlgoAPI_Fuse, "cut": BRepAlgoAPI_Cut, "common": BRepAlgoAPI_Common}[kind]
    op = cls()
    op.SetArguments(_list(targets))
    op.SetTools(_list(tools))
    op.SetFuzzyValue(fuzzy)
    op.SetRunParallel(PARALLEL_BOOLEANS)
    op.SetNonDestructive(True)
    try:
        op.SetUseOBB(True)
    except Exception:  # noqa: BLE001
        pass
    op.Build()
    if not op.IsDone() or (hasattr(op, "HasErrors") and op.HasErrors()):
        raise KernelError(f"boolean {kind} failed")
    return op


def boolean_shapes(kind, a, b):
    """Plain shape boolean without naming (kind: fuse|cut|common)."""
    op = _bool(kind, a if isinstance(a, list) else [a], b if isinstance(b, list) else [b])
    return op.Shape()


def bboxes_overlap(a, b, tol=1e-6):
    ba, bb = bbox(a), bbox(b)
    if ba is None or bb is None:
        return False
    return all(ba[0][i] <= bb[1][i] + tol and bb[0][i] <= ba[1][i] + tol for i in range(3))


@dataclass
class Tool:
    """A solid used by a feature to add / remove material, with names for its faces."""
    shape: object
    names: dict
    tags: dict = field(default_factory=dict)     # carried onto the body when the tool becomes one ("new")

    def faces(self):
        return topo.faces(self.shape)


def apply_tool(bodies: dict, tool: Tool, op: str, scope: list | None, fid: str, new_name=None, counter=None) -> tuple[dict, list]:
    """Apply a tool solid to the body set.

    op: 'new' | 'add' | 'remove' | 'intersect'.  scope: body ids the tool may affect (None = all solid bodies).
    Returns (new bodies dict, affected body ids)."""
    bodies = dict(bodies)
    affected = []
    kind = shape_kind(tool.shape)
    if kind != "solid":
        op = "new"                  # a surface or a curve is never merged into / cut out of solids
    if op == "new":
        sols = solids_of(tool.shape) or [tool.shape]
        for s in sols:
            bid = _new_body_id(bodies, fid)
            nm = {hash(f): tool.names.get(hash(f), f"{fid}/face/{i}") for i, f in enumerate(topo.faces(s))}
            bodies[bid] = Body(id=bid, shape=s, names=nm, name=new_name or _auto_name(bodies, kind), created_by=fid,
                               kind=kind, tags=dict(getattr(tool, "tags", None) or {}))
            affected.append(bid)
        return bodies, affected

    ids = [b for b in (scope if scope is not None else list(bodies)) if b in bodies and bodies[b].kind == "solid"]
    ids = [b for b in ids if bboxes_overlap(bodies[b].shape, tool.shape)]
    if op == "add":
        if not ids:  # nothing to merge with: becomes a new body
            return apply_tool(bodies, tool, "new", scope, fid, new_name)
        targets = [bodies[b] for b in ids]
        bop = _bool("fuse", [targets[0].shape], [t.shape for t in targets[1:]] + [tool.shape])
        res = bop.Shape()
        names_in = dict(tool.names)
        in_faces = list(tool.faces())
        for t in targets:
            names_in.update(t.names)
            in_faces += t.faces()
        names = propagate(names_in, in_faces, bop, res)
        res, names = unify(res, names)
        sols = solids_of(res)
        if not sols:
            raise KernelError("union produced no solid")
        # tool did not touch some targets -> those come back as separate solids; keep ids by overlap
        keep = targets[0]
        for t in targets[1:]:
            bodies.pop(t.id, None)
        if len(sols) == 1:
            nm = _names_for(sols[0], names, fid)
            bodies[keep.id] = keep.with_shape(sols[0], nm)
            affected.append(keep.id)
        else:
            _assign_solids(bodies, targets, sols, names, fid, affected)
        return bodies, affected

    if op in ("remove", "intersect"):
        for bid in ids:
            body = bodies[bid]
            bop = _bool("cut" if op == "remove" else "common", [body.shape], [tool.shape])
            res = bop.Shape()
            names_in = dict(body.names)
            names_in.update(tool.names)
            names = propagate(names_in, body.faces() + tool.faces(), bop, res)
            sols = solids_of(res)
            if not sols:
                if op == "remove":
                    # completely removed
                    bodies.pop(bid)
                    affected.append(bid)
                else:
                    bodies.pop(bid)
                    affected.append(bid)
                continue
            if abs(volume(res) - volume(body.shape)) < 1e-9 and len(sols) == 1 and op == "remove":
                continue  # the tool missed this body
            sols.sort(key=lambda s: -volume(s))
            bodies[bid] = body.with_shape(sols[0], _names_for(sols[0], names, fid))
            affected.append(bid)
            for k, s in enumerate(sols[1:]):
                nid = _new_body_id(bodies, fid)
                bodies[nid] = Body(id=nid, shape=s, names=_names_for(s, names, fid), name=_auto_name(bodies), created_by=fid)
                affected.append(nid)
        return bodies, affected
    raise KernelError(f"unknown operation '{op}'")


def _names_for(solid, names, fid):
    nm = {hash(f): names[hash(f)] for f in topo.faces(solid) if hash(f) in names}
    return name_new_faces(solid, nm, f"{fid}/new")


def _assign_solids(bodies, targets, sols, names, fid, affected):
    """After a multi-target fuse giving several solids: each solid keeps the id of the first target it contains."""
    used = set()
    for s in sols:
        owner = None
        for t in targets:
            if t.id in used:
                continue
            c = mass_props(t.shape)["com"]
            if _point_in_solid(s, c) or bboxes_overlap(s, t.shape):
                owner = t
                break
        if owner is None:
            nid = _new_body_id(bodies, fid)
            bodies[nid] = Body(id=nid, shape=s, names=_names_for(s, names, fid), name=_auto_name(bodies), created_by=fid)
            affected.append(nid)
        else:
            used.add(owner.id)
            bodies[owner.id] = owner.with_shape(s, _names_for(s, names, fid))
            affected.append(owner.id)


def _point_in_solid(solid, p, tol=1e-6):
    c = BRepClass3d_SolidClassifier(solid, gp_Pnt(*p), tol)
    return c.State() in (TopAbs_IN, TopAbs_ON)


def point_in_solid(solid, p, tol=1e-6):
    return _point_in_solid(solid, p, tol)


def _new_body_id(bodies, fid):
    if fid not in bodies:
        return fid
    n = 1
    while f"{fid}.{n}" in bodies:
        n += 1
    return f"{fid}.{n}"


def _auto_name(bodies, kind="solid"):
    word = {"surface": "Surface", "curve": "Curve", "composite": "Composite"}.get(kind, "Part")
    used = {b.name for b in bodies.values()}
    n = 1
    while f"{word} {n}" in used:
        n += 1
    return f"{word} {n}"


def body_props(body, density_kg_m3=None) -> dict:
    """Mass properties that make sense for the kind of body: a surface has an area and no volume, a curve a length."""
    if body.kind in ("solid", "composite"):
        return mass_props(body.shape, density_kg_m3)
    p = GProp_GProps()
    if body.kind == "surface":
        BRepGProp.SurfaceProperties_s(body.shape, p)
        out = {"volume_mm3": 0.0, "area_mm2": p.Mass()}
    else:
        BRepGProp.LinearProperties_s(body.shape, p)
        out = {"volume_mm3": 0.0, "area_mm2": 0.0, "length_mm": p.Mass()}
    c = p.CentreOfMass()
    out["com"] = [c.X(), c.Y(), c.Z()]
    out["kind"] = body.kind
    return out


def shape_kind(shape) -> str:
    """'solid' | 'surface' (faces but no solid) | 'curve' (edges only)."""
    if solids_of(shape):
        return "solid"
    return "surface" if topo.faces(shape) else "curve"


# --------------------------------------------------------------------------- profiles & sweeps
def make_face_from_regions(region_faces: list):
    """Union coplanar region faces (which share edges) into as few faces as possible."""
    if len(region_faces) == 1:
        return [region_faces[0]]
    c = compound(region_faces)
    try:
        sew = BRepBuilderAPI_Sewing(1e-6)
        for f in region_faces:
            sew.Add(f)
        sew.Perform()
        u = ShapeUpgrade_UnifySameDomain(sew.SewedShape(), False, True, False)
        u.Build()
        fs = topo.faces(u.Shape())
        if fs:
            return fs
    except Exception:  # noqa: BLE001
        pass
    return list(region_faces)


def _entity_for_edge(edge, sketch_edges: dict):
    """Which sketch entity does this (profile) edge lie on?  Geometric match."""
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    ad = BRepAdaptor_Curve(edge)
    um = (ad.FirstParameter() + ad.LastParameter()) / 2
    pts = [ad.Value(um), ad.Value(ad.FirstParameter() * 0.7 + ad.LastParameter() * 0.3)]
    best, bd = None, 1e9
    for eid, se in sketch_edges.items():
        d = 0.0
        for p in pts:
            ex = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(p).Vertex(), se)
            ex.Perform()
            d += ex.Value() if ex.IsDone() else 1e9
        if d < bd:
            best, bd = eid, d
    return best if bd < 1e-4 else None


def prism(faces: list, vec, fid: str, sketch_edges: dict | None = None, both=None, draft_deg: float = 0.0) -> Tool:
    """Extrude planar faces along vec.  both = second vector for the opposite direction (two-sided).
    draft_deg tapers the side faces about the profile plane (positive = narrower along vec; not with `both`)."""
    vec = v3(vec)
    solids, names = [], {}
    for k, f in enumerate(faces):
        base = f
        v = vec
        moved = None
        if both is not None:
            b = v3(both)
            tr = np.eye(4)
            tr[:3, 3] = b
            moved = BRepBuilderAPI_Transform(f, gp_trsf(tr), True)
            base = TopoDS.Face(moved.Shape())
            v = vec - b
        if np.linalg.norm(v) < 1e-9:
            raise KernelError("extrude depth is zero")
        mk = BRepPrimAPI_MakePrism(base, gp_Vec(*v), True)
        mk.Build()
        s = mk.Shape()
        nm = {}
        for e0 in topo.edges(f):
            # the sketch curve is found from the edge where it was drawn; the prism may start somewhere else
            ent = _entity_for_edge(e0, sketch_edges) if sketch_edges else None
            e = moved.ModifiedShape(e0) if moved is not None else e0
            for g in mk.Generated(e):
                if g.ShapeType() == TopAbs_FACE:
                    nm[hash(g)] = f"{fid}/side/{ent}" if ent else f"{fid}/side"
        first, last = mk.FirstShape(), mk.LastShape()
        for ff in topo.faces(first) if first.ShapeType() != TopAbs_FACE else [first]:
            nm[hash(ff)] = f"{fid}/start"
        for ff in topo.faces(last) if last.ShapeType() != TopAbs_FACE else [last]:
            nm[hash(ff)] = f"{fid}/end"
        if abs(draft_deg) > 1e-9 and both is None:
            c = face_info(f)["centroid"]
            s, nm = _draft_sides(s, nm, Plane(c, _any_perp(v), v), draft_deg, fid)
        names.update(nm)
        solids.append(s)
    return _merge_tools(solids, names, fid)


def _any_perp(n):
    n = unit(n)
    a = np.array([1.0, 0, 0]) if abs(n[0]) < 0.9 else np.array([0, 1.0, 0])
    return unit(a - (a @ n) * n)


def _draft_sides(solid, names: dict, neutral: Plane, angle_deg: float, fid: str):
    """Taper every face named <fid>/side... of a freshly made prism about the neutral plane."""
    mk = BRepOffsetAPI_DraftAngle(solid)
    d = gp_Dir(*neutral.normal)
    for f in topo.faces(solid):
        parts = names.get(hash(f), "").split("/")
        if len(parts) > 1 and parts[1] == "side":
            try:
                mk.Add(f, d, math.radians(angle_deg), neutral.gp_pln())
                ok = mk.AddDone()
            except Exception:  # noqa: BLE001
                ok = False
            if not ok:
                raise KernelError("a side of this profile cannot be tapered (draft works on straight lines and arcs)")
    try:
        mk.Build()
        ok = mk.IsDone()
    except Exception:  # noqa: BLE001
        ok = False
    if not ok:
        raise KernelError("the draft failed (angle too large for this depth?)")
    res = mk.Shape()
    sols = solids_of(res)
    if len(sols) != 1 or not is_valid(res) or volume(res) < 1e-9:
        raise KernelError("the draft angle is too large for this depth: the sides cross before the end")
    out = _modified_names(names, topo.faces(solid), mk, res)
    name_new_faces(res, out, f"{fid}/side")
    return sols[0], out


def _merge_tools(solids, names, fid) -> Tool:
    if len(solids) == 1:
        shape = solids[0]
    else:
        try:
            op = _bool("fuse", [solids[0]], solids[1:])
            res = op.Shape()
            in_faces = [f for s in solids for f in topo.faces(s)]
            names = propagate(names, in_faces, op, res)
            shape, names = unify(res, names)
        except KernelError:
            shape = compound(solids)
    name_new_faces(shape, names, f"{fid}/new")
    return Tool(shape, names)


def revolve(faces: list, axis: Axis, angle_deg: float, fid: str, sketch_edges=None, start_deg: float = 0.0) -> Tool:
    solids, names = [], {}
    for f in faces:
        base = f
        if abs(start_deg) > 1e-12:
            from .geom import T_rotate
            base = TopoDS.Face(BRepBuilderAPI_Transform(f, gp_trsf(T_rotate(axis, start_deg)), True).Shape())
        full = abs(abs(angle_deg) - 360.0) < 1e-9
        mk = BRepPrimAPI_MakeRevol(base, axis.gp_ax1(), math.radians(angle_deg), True) if not full else \
            BRepPrimAPI_MakeRevol(base, axis.gp_ax1(), True)
        mk.Build()
        if not mk.IsDone():
            raise KernelError("revolve failed (does the profile cross the axis?)")
        s = mk.Shape()
        for e in topo.edges(base):
            ent = _entity_for_edge(e, sketch_edges) if sketch_edges else None
            for g in mk.Generated(e):
                if g.ShapeType() == TopAbs_FACE:
                    names[hash(g)] = f"{fid}/side/{ent}" if ent else f"{fid}/side"
        if not full:
            for ff in topo.faces(mk.FirstShape()):
                names[hash(ff)] = f"{fid}/start"
            for ff in topo.faces(mk.LastShape()):
                names[hash(ff)] = f"{fid}/end"
        solids.append(s)
    return _merge_tools(solids, names, fid)


def wire_from_edges(edges: list):
    """Connect edges into one wire (order found automatically)."""
    from OCP.ShapeAnalysis import ShapeAnalysis_FreeBounds
    from OCP.TopTools import TopTools_HSequenceOfShape  # type: ignore
    mk = BRepBuilderAPI_MakeWire()
    lst = _list(edges)
    mk.Add(lst)
    if not mk.IsDone():
        raise KernelError("edges do not form a connected path")
    return mk.Wire()


def sweep(faces: list, path_wire, fid: str) -> Tool:
    solids, names = [], {}
    for f in faces:
        try:
            mk = BRepOffsetAPI_MakePipe(path_wire, f)
            mk.Build()
            s = mk.Shape()
        except Exception as e:  # noqa: BLE001
            raise KernelError(f"sweep failed: {e}") from e
        if not is_valid(s):
            raise KernelError("sweep produced invalid geometry (path too tight for the profile?)")
        solids.append(s)
    t = _merge_tools(solids, names, fid)
    t.names = name_new_faces(t.shape, {}, f"{fid}/sweep")
    return t


def loft(wires: list, fid: str, ruled=False, solid=True) -> Tool:
    mk = BRepOffsetAPI_ThruSections(solid, ruled, 1e-6)
    for w in wires:
        if w.ShapeType() == TopAbs_VERTEX:
            mk.AddVertex(TopoDS.Vertex(w))
        else:
            mk.AddWire(TopoDS.Wire(w))
    mk.CheckCompatibility(True)
    mk.Build()
    if not mk.IsDone():
        raise KernelError("loft failed")
    s = mk.Shape()
    names = {}
    try:
        for ff in topo.faces(mk.FirstShape()):
            names[hash(ff)] = f"{fid}/start"
        for ff in topo.faces(mk.LastShape()):
            names[hash(ff)] = f"{fid}/end"
    except Exception:  # noqa: BLE001
        pass
    name_new_faces(s, names, f"{fid}/side")
    return Tool(s, names)


def outer_wire(face):
    from OCP.BRepTools import BRepTools
    return BRepTools.OuterWire_s(face)


# --------------------------------------------------------------------------- helices
def helix_edge(axis: Axis, xdir, radius: float, pitch: float, t0: float, t1: float, z0: float = 0.0, left=False,
               taper_deg: float = 0.0, a0: float = 0.0):
    """One helical edge about `axis`, from turn t0 to turn t1 (may be fractional).

    The point at turn t is at angle a0 ± 2*pi*t from xdir and at height z0 + pitch*t along the axis; with a taper
    the radius grows by tan(taper) per unit of height (radius is the value at height 0).  Right-handed unless left."""
    from OCP.Geom import Geom_CylindricalSurface, Geom_ConicalSurface
    from OCP.Geom2d import Geom2d_Line, Geom2d_TrimmedCurve
    from OCP.gp import gp_Ax3, gp_Pnt2d, gp_Dir2d
    from OCP.BRepLib import BRepLib
    ax = gp_Ax3(gp_Pnt(*axis.origin), gp_Dir(*axis.dir), gp_Dir(*unit(xdir)))
    du = -2 * math.pi if left else 2 * math.pi
    if abs(taper_deg) < 1e-9:
        surf = Geom_CylindricalSurface(ax, radius)
        dv = pitch
    else:
        surf = Geom_ConicalSurface(ax, math.radians(taper_deg), radius)
        dv = pitch / math.cos(math.radians(taper_deg))          # v runs along the slant
    L = math.hypot(du, dv)
    v0 = z0 if abs(taper_deg) < 1e-9 else z0 / math.cos(math.radians(taper_deg))
    line = Geom2d_Line(gp_Pnt2d(a0, v0), gp_Dir2d(du, dv))
    seg = Geom2d_TrimmedCurve(line, L * t0, L * t1, True)
    e = BRepBuilderAPI_MakeEdge(seg, surf).Edge()
    BRepLib.BuildCurves3d_s(e, 1e-7, MaxSegment=2000)
    return e


def helix_wire(axis: Axis, xdir, radius, pitch, turns, left=False, taper_deg=0.0, a0=0.0):
    """A helix as a wire of one edge per turn (long single edges are poorly parametrised)."""
    mk = BRepBuilderAPI_MakeWire()
    t = 0.0
    while t < turns - 1e-9:
        t1 = min(t + 1.0, turns)
        mk.Add(helix_edge(axis, xdir, radius, pitch, t, t1, 0.0, left, taper_deg, a0))
        t = t1
    if not mk.IsDone():
        raise KernelError("could not build the helix")
    return mk.Wire()


def helical_solid(axis: Axis, xdir, profile: list, pitch: float, turns: float, fid: str, roles: list | None = None,
                  left=False, end_radii: list | None = None, fade_turns: float = 0.5) -> Tool:
    """Sweep a closed polygon helically about an axis: the solid of a thread groove or ridge.

    profile: [(r, z), ...] in the half-plane through the axis (z along the axis, measured from axis.origin) at
    turn 0; the polygon must not be wider (in z) than the pitch at any radius, or the turns would overlap.
    roles: a name for the face swept by each polygon edge i -> i+1 (faces are named <fid>/<role>).
    end_radii: the radius of each polygon point at the last turn; over the last `fade_turns` turns the points
    move there in a straight taper (a thread run-out: the groove rises out of the material instead of stopping dead).
    The faces are exact ruled surfaces between helices, one set per turn, so booleans stay fast and clean."""
    from OCP.BRepFill import BRepFill
    n = len(profile)
    x = unit(xdir)
    y = np.cross(axis.dir, x)
    sgn = -1.0 if left else 1.0
    fade = min(fade_turns, turns) if end_radii is not None else 0.0
    # segments of at most one turn: (t0, t1, fraction of the fade done at t0, at t1)
    segs = []
    t, main = 0.0, turns - fade
    while t < main - 1e-9:
        t1 = min(t + 1.0, main)
        segs.append((t, t1, 0.0, 0.0))
        t = t1
    t = main
    while t < turns - 1e-9:
        t1 = min(t + 1.0, turns)
        segs.append((t, t1, (t - main) / fade, (t1 - main) / fade))
        t = t1
    sew = BRepBuilderAPI_Sewing(1e-6)
    made = []
    for t0, t1, f0, f1 in segs:
        hs = []
        for k, (r, z) in enumerate(profile):
            if f1 <= 0.0:
                hs.append(helix_edge(axis, x, r, pitch, t0, t1, z, left))
                continue
            ra = r + (end_radii[k] - r) * f0
            rb = r + (end_radii[k] - r) * f1
            taper = math.degrees(math.atan((rb - ra) / (pitch * (t1 - t0))))
            ax = Axis(axis.origin + axis.dir * (z + pitch * t0), axis.dir)
            hs.append(helix_edge(ax, x, ra, pitch, 0.0, t1 - t0, 0.0, left, taper, a0=sgn * 2 * math.pi * t0))
        for i in range(n):
            f = BRepFill.Face_s(hs[i], hs[(i + 1) % n])
            sew.Add(f)
            made.append((f, roles[i] if roles else "thread"))
    for tt, role, radii in ((0.0, "start", None), (turns, "end", end_radii)):
        a = sgn * 2 * math.pi * tt
        rad = x * math.cos(a) + y * math.sin(a)
        f = polygon_face([axis.origin + rad * (radii[k] if radii is not None else r) + axis.dir * (z + pitch * tt)
                          for k, (r, z) in enumerate(profile)])
        sew.Add(f)
        made.append((f, role))
    sew.Perform()
    sh = sew.SewedShape()
    if sh.ShapeType() != TopAbs_SHELL or sew.NbFreeEdges() > 0:
        raise KernelError("could not close the thread surface")
    solid = BRepBuilderAPI_MakeSolid(TopoDS.Shell(sh)).Solid()
    if volume(solid) < 0:
        solid.Reverse()
    names = {}
    res = {hash(f) for f in topo.faces(solid)}
    for f, role in made:
        m = sew.ModifiedSubShape(f) if sew.IsModifiedSubShape(f) else (sew.Modified(f) if sew.IsModified(f) else f)
        if hash(m) in res:
            names[hash(m)] = f"{fid}/{role}"
    name_new_faces(solid, names, f"{fid}/thread")
    return Tool(solid, names)


def wrap_face_solid(face, axis: Axis, touch, across, radius: float, r_lo: float, r_hi: float):
    """Wrap a flat face round a cylinder and give it thickness: the solid between radii r_lo and r_hi.

    The face lies in a plane parallel to the axis.  `touch` is the point of that plane's picture on the cylinder
    of `radius` (on the line where the plane would touch it); `across` is the in-plane unit direction square to the
    axis.  A point of the face at distance d along `across` from `touch` ends up d / radius radians round the
    cylinder, so lengths are kept on the cylinder of that radius.  Exact: curves are mapped pole by pole."""
    from OCP.BRepFill import BRepFill
    from OCP.BRepLib import BRepLib
    from OCP.BRepTools import BRepTools_WireExplorer
    from OCP.Geom import Geom_CylindricalSurface, Geom_TrimmedCurve
    from OCP.Geom2d import Geom2d_BSplineCurve
    from OCP.GeomConvert import GeomConvert
    from OCP.collections import Array1_gp_Pnt2d, Array1_double, Array1_int
    from OCP.gp import gp_Ax3, gp_Pnt2d
    from OCP.ShapeFix import ShapeFix_Face, ShapeFix_Shape
    from OCP.TopExp import TopExp_Explorer as _Ex
    a = axis.dir
    touch = v3(touch)
    centre = axis.origin + a * float((touch - axis.origin) @ a)
    u = unit(touch - centre)                            # from the axis out to the touch line
    sign = 1.0 if float(v3(across) @ np.cross(a, u)) > 0 else -1.0
    surf = {r: Geom_CylindricalSurface(gp_Ax3(gp_Pnt(*centre), gp_Dir(*a), gp_Dir(*(-u))), r) for r in (r_lo, r_hi)}
    span = [0.0]

    def on_cyl(edge, r):
        u0, u1 = BRep_Tool.Range_s(edge)
        bs = GeomConvert.CurveToBSplineCurve_s(Geom_TrimmedCurve(BRep_Tool.Curve_s(edge, 0.0, 1.0), u0, u1))
        n = bs.NbPoles()
        poles, w = Array1_gp_Pnt2d(1, n), Array1_double(1, n)
        for i in range(1, n + 1):
            q = bs.Pole(i)
            d = np.array([q.X(), q.Y(), q.Z()]) - touch
            th = sign * float(d @ v3(across)) / radius
            span[0] = max(span[0], abs(th))
            poles.SetValue(i, gp_Pnt2d(math.pi + th, float(d @ a)))
            w.SetValue(i, bs.Weight(i))
        nk = bs.NbKnots()
        kn, mu = Array1_double(1, nk), Array1_int(1, nk)
        for i in range(1, nk + 1):
            kn.SetValue(i, bs.Knot(i))
            mu.SetValue(i, bs.Multiplicity(i))
        e = BRepBuilderAPI_MakeEdge(Geom2d_BSplineCurve(poles, w, kn, mu, bs.Degree(), bs.IsPeriodic()), surf[r]).Edge()
        BRepLib.BuildCurves3d_s(e, 1e-7)
        return e
    sew = BRepBuilderAPI_Sewing(1e-6)
    caps = {r_lo: [], r_hi: []}
    outer = BRepTools.OuterWire_s(face)
    wires = [outer]
    ex = _Ex(face, TopAbs_WIRE)
    while ex.More():
        if not ex.Current().IsSame(outer):
            wires.append(TopoDS.Wire(ex.Current()))
        ex.Next()
    for wire in wires:
        we = BRepTools_WireExplorer(wire, face)
        lo, hi = [], []
        while we.More():
            e0, e1 = on_cyl(we.Current(), r_lo), on_cyl(we.Current(), r_hi)
            lo.append(e0)
            hi.append(e1)
            sew.Add(BRepFill.Face_s(e0, e1))                 # the wall: straight radial lines between the two copies
            we.Next()
        for r, es in ((r_lo, lo), (r_hi, hi)):
            mk = BRepBuilderAPI_MakeWire()
            for e in es:
                mk.Add(e)
            if not mk.IsDone():
                raise KernelError("could not wrap the outline of the profile")
            caps[r].append(mk.Wire())
    if span[0] > math.pi - 0.05:
        raise KernelError("the profile is wider than the cylinder's circumference: it would wrap onto itself")
    for r in (r_lo, r_hi):
        mf = BRepBuilderAPI_MakeFace(surf[r], caps[r][0], True)
        for wire in caps[r][1:]:
            mf.Add(wire)
        sf = ShapeFix_Face(mf.Face())
        sf.FixOrientation()
        sf.Perform()
        sew.Add(sf.Face())
    sew.Perform()
    sh = sew.SewedShape()
    if sh.ShapeType() != TopAbs_SHELL or sew.NbFreeEdges() > 0:
        raise KernelError("could not close the wrapped shape")
    solid = BRepBuilderAPI_MakeSolid(TopoDS.Shell(sh)).Solid()
    if not is_valid(solid):
        fx = ShapeFix_Shape(solid)
        fx.Perform()
        sols = solids_of(fx.Shape())
        if len(sols) == 1:
            solid = sols[0]
    if volume(solid) < 0:
        solid.Reverse()
    if not is_valid(solid):
        raise KernelError("the wrapped shape is not a valid solid")
    return solid


def tube_tool(axis: Axis, r_in: float, r_out: float, length: float, fid: str, role="tube") -> Tool:
    """A hollow cylinder (r_in = 0 gives a plain one) starting at axis.origin."""
    outer = cylinder_tool(axis, r_out, length, fid, role)
    if r_in <= 1e-9:
        return outer
    ax = gp_Ax2(gp_Pnt(*(axis.origin - axis.dir * 1.0)), gp_Dir(*axis.dir))
    inner = BRepPrimAPI_MakeCylinder(ax, r_in, length + 2.0).Shape()
    return cut_tool(outer, Tool(inner, fresh_names(inner, fid, role + "_in")), fid)


# --------------------------------------------------------------------------- local operations on a body
def fillet(body: Body, edges: list, radius: float, fid: str, radius2: float | None = None, profile: list | None = None) -> Body:
    """Round edges.  radius2 makes a variable fillet: the radius runs linearly from radius at the start of each
    edge (or smooth run of edges) to radius2 at its end.  profile = [(position 0..1, radius), ...] gives the radius at
    control points along the edge instead (interpolated smoothly between them)."""
    mk = BRepFilletAPI_MakeFillet(body.shape)
    arr = None
    if profile:
        from OCP.collections import Array1_gp_Pnt2d
        from OCP.gp import gp_Pnt2d
        pts = sorted((float(u), float(r)) for u, r in profile)
        arr = Array1_gp_Pnt2d(1, len(pts))
        for i, (u, r) in enumerate(pts):
            arr.SetValue(i + 1, gp_Pnt2d(u, r))
    for e in edges:
        try:
            if arr is not None:
                mk.Add(arr, e)
            elif radius2 is None or abs(radius2 - radius) < 1e-12:
                mk.Add(radius, e)
            else:
                mk.Add(radius, radius2, e)
        except Exception as ex:  # noqa: BLE001
            raise KernelError("one of the edges cannot be filleted") from ex
    try:
        mk.Build()
        ok = mk.IsDone()
    except Exception:  # noqa: BLE001
        ok = False
    if ok and not solids_of(mk.Shape()):
        ok = False
    if not ok:
        big = max([radius, radius2 or 0.0] + [r for _, r in (profile or [])])
        raise KernelError(f"fillet of {big:g} mm failed (radius too large for the neighbouring faces?)")
    res = mk.Shape()
    names = propagate(body.names, body.faces(), mk, res)
    for k, e in enumerate(edges):
        for g in mk.Generated(e):
            if g.ShapeType() == TopAbs_FACE and hash(g) not in names:
                names[hash(g)] = f"{fid}/fillet/{k}"
    for v in body.vertices():
        try:
            for g in mk.Generated(v):
                if g.ShapeType() == TopAbs_FACE and hash(g) not in names:
                    names[hash(g)] = f"{fid}/corner"
        except Exception:  # noqa: BLE001
            pass
    name_new_faces(res, names, f"{fid}/fillet")
    sol = solids_of(res)
    return body.with_shape(sol[0] if len(sol) == 1 else res, names)


def chamfer(body: Body, edges: list, d1: float, fid: str, d2: float | None = None, angle_deg: float | None = None,
            flip: bool = False) -> Body:
    """Bevel edges: equal distance, two distances (d2), or a distance and an angle.  For the unequal kinds d1 is
    measured on one of the edge's two faces: the one whose name sorts first, or the other with flip."""
    mk = BRepFilletAPI_MakeChamfer(body.shape)
    ef = body.edge_faces()
    for e in edges:
        if angle_deg is None and (d2 is None or abs(d2 - d1) < 1e-12):
            mk.Add(d1, e)
            continue
        fs = sorted(ef.get(hash(e), []), key=lambda f: (body.face_name(f), _sig_key(f)))
        if len(fs) < 2:
            raise KernelError("chamfer edge has no face")
        ref = fs[1] if flip else fs[0]
        if angle_deg is not None:
            mk.AddDA(d1, math.radians(angle_deg), e, ref)
        else:
            mk.Add(d1, d2, e, ref)
    try:
        mk.Build()
        ok = mk.IsDone()
    except Exception:  # noqa: BLE001
        ok = False
    if not ok:
        raise KernelError(f"chamfer of {d1:g} mm failed")
    res = mk.Shape()
    names = propagate(body.names, body.faces(), mk, res)
    for k, e in enumerate(edges):
        for g in mk.Generated(e):
            if g.ShapeType() == TopAbs_FACE and hash(g) not in names:
                names[hash(g)] = f"{fid}/chamfer/{k}"
    name_new_faces(res, names, f"{fid}/chamfer")
    sol = solids_of(res)
    return body.with_shape(sol[0] if len(sol) == 1 else res, names)


def shell(body: Body, remove_faces: list, thickness: float, fid: str, outward=False, per_face: list | None = None) -> Body:
    """Hollow a solid, opening the given faces.  per_face = [(face, thickness)] gives single walls another thickness."""
    from OCP.BRepOffset import BRepOffset_Skin, BRepOffset_MakeOffset
    from OCP.GeomAbs import GeomAbs_Intersection, GeomAbs_Arc
    t = thickness if outward else -thickness
    if per_face:
        mk = BRepOffset_MakeOffset()
        try:
            mk.Initialize(body.shape, t, 1e-4, BRepOffset_Skin, False, False, GeomAbs_Intersection, False)
            for f in remove_faces:
                mk.AddFace(f)
            for f, tf in per_face:
                mk.SetOffsetOnFace(f, tf if outward else -tf)
            mk.MakeThickSolid()
            ok = mk.IsDone()
        except Exception:  # noqa: BLE001
            ok = False
    else:
        mk = BRepOffsetAPI_MakeThickSolid()
        try:
            mk.MakeThickSolidByJoin(body.shape, _list(remove_faces), t, 1e-4, BRepOffset_Skin, False, False, GeomAbs_Intersection)
            mk.Build()
            ok = mk.IsDone()
        except Exception:  # noqa: BLE001
            ok = False
    if not ok:
        raise KernelError("shell failed (thickness too large for the smallest feature?)")
    res = mk.Shape()
    names = propagate(body.names, body.faces(), mk, res)
    for f in body.faces():
        nm = body.names.get(hash(f))
        try:
            for g in mk.Generated(f):
                if g.ShapeType() == TopAbs_FACE and hash(g) not in names:
                    names[hash(g)] = f"{fid}/inner/{nm}"
        except Exception:  # noqa: BLE001
            pass
    name_new_faces(res, names, f"{fid}/shell")
    sol = solids_of(res)
    if not sol or not is_valid(res):
        raise KernelError("shell produced invalid geometry")
    return body.with_shape(sol[0] if len(sol) == 1 else res, names)


def draft(body: Body, faces: list, neutral: Plane, angle_deg: float, fid: str) -> Body:
    mk = BRepOffsetAPI_DraftAngle(body.shape)
    d = gp_Dir(*neutral.normal)
    for f in faces:
        mk.Add(f, d, math.radians(angle_deg), neutral.gp_pln())
        if not mk.AddDone():
            raise KernelError("draft cannot be applied to one of the faces")
    mk.Build()
    if not mk.IsDone():
        raise KernelError("draft failed")
    res = mk.Shape()
    names = _modified_names(body.names, body.faces(), mk, res)      # drafted faces keep their names
    name_new_faces(res, names, f"{fid}/draft")
    return body.with_shape(res, names)


def delete_faces(body: Body, faces: list, fid: str) -> Body:
    """Remove faces and heal the gap by extending the neighbouring faces (holes, pockets, bosses, fillets...)."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Defeaturing
    df = BRepAlgoAPI_Defeaturing()
    df.SetShape(body.shape)
    for f in faces:
        df.AddFaceToRemove(f)
    df.SetRunParallel(PARALLEL_BOOLEANS)
    df.SetToFillHistory(True)
    try:
        df.Build()
        ok = df.IsDone() and not (hasattr(df, "HasErrors") and df.HasErrors())
    except Exception:  # noqa: BLE001
        ok = False
    if not ok:
        raise KernelError("these faces cannot be removed: their neighbours do not close the gap when extended")
    res = df.Shape()
    sols = solids_of(res)
    if len(sols) != 1 or not is_valid(res):
        raise KernelError("removing these faces does not leave a valid solid")
    gone = {hash(f) for f in faces}
    left = [f for f in topo.faces(res) if hash(f) in gone]
    if left or abs(volume(res) - volume(body.shape)) < 1e-12 and len(topo.faces(res)) == len(body.faces()):
        raise KernelError("these faces cannot be removed: their neighbours do not close the gap when extended")
    names = propagate(body.names, [f for f in body.faces() if hash(f) not in gone], df, res)
    name_new_faces(res, names, f"{fid}/heal")
    return body.with_shape(sols[0], names)


def offset_faces(body: Body, faces: list, distance: float, fid: str) -> Body:
    """Move faces of any type along their normals (positive = outward, adding material); the neighbours are
    extended or trimmed to follow.  A cylinder changes radius, a sphere too, a flat face moves parallel."""
    from OCP.BRepOffset import BRepOffset_MakeOffset, BRepOffset_Skin
    from OCP.GeomAbs import GeomAbs_Intersection
    # faces that run smoothly into a neighbour (a fillet, the round end of a slot) can only move together with it
    ef = body.edge_faces()
    sel = {hash(f) for f in faces}
    for f in faces:
        for e in topo.edges(f):
            fs = ef.get(hash(e), [])
            if len(fs) == 2 and any(hash(g) not in sel for g in fs) and hash(fs[0]) != hash(fs[1]) \
                    and edge_convexity(body, e, ef) == "smooth":
                raise KernelError("a selected face runs smoothly into a neighbour that is not selected (a fillet, or the "
                                  "round end of a slot): select the whole smooth run of faces, or remove the fillet with "
                                  "Delete face first")
    for f in faces:                 # a round face cannot shrink through its own axis / centre
        i = face_info(f)
        pn = face_sample(f) if i["type"] in ("cylinder", "sphere") else None
        if pn is None:
            continue
        if i["type"] == "cylinder":
            o, a = np.array(i["axis"]["origin"]), np.array(i["axis"]["dir"])
            radial = pn[0] - (o + a * float((pn[0] - o) @ a))
        else:
            radial = pn[0] - np.array(i["center"])
        new_r = i["radius"] + distance * (1.0 if float(radial @ pn[1]) > 0 else -1.0)
        if new_r <= 1e-6:
            raise KernelError(f"a round face of radius {i['radius']:g} mm cannot move {abs(distance):g} mm inward: it would "
                              f"close up (use Delete face to remove it)")
    mo = BRepOffset_MakeOffset()
    mo.Initialize(body.shape, 0.0, 1e-6, BRepOffset_Skin, False, False, GeomAbs_Intersection, False)
    for f in faces:
        mo.SetOffsetOnFace(f, distance)
    try:
        mo.MakeOffsetShape()
        ok = mo.IsDone()
    except Exception:  # noqa: BLE001
        ok = False
    res = mo.Shape() if ok else None
    sols = []
    if res is not None and not res.IsNull():
        sols = solids_of(res)
        if not sols:                                    # the offset comes back as closed shells
            try:
                from OCP.TopExp import TopExp_Explorer as _Ex
                ex = _Ex(res, TopAbs_SHELL)
                while ex.More():
                    sols.append(BRepBuilderAPI_MakeSolid(TopoDS.Shell(ex.Current())).Solid())
                    ex.Next()
            except Exception:  # noqa: BLE001
                sols = []
    if not ok or len(sols) != 1 or not is_valid(sols[0]):
        raise KernelError(f"the faces cannot be moved by {distance:g} mm (a neighbouring face runs out, or the face would vanish)")
    solid = sols[0]
    if volume(solid) < 0:
        solid.Reverse()
    # OpenCascade answers some impossible requests with a different, valid solid: check the result is what was asked
    scale = max(float(np.linalg.norm(np.array(bbox(body.shape)[1]) - np.array(bbox(body.shape)[0]))), 1.0)
    tol = 1e-6 * scale + 1e-6
    sel = {hash(f) for f in faces}
    near = set(sel)
    for f in faces:
        for e in topo.edges(f):
            for g in ef.get(hash(e), []):
                near.add(hash(g))
    for f in faces:
        pn = face_sample(f)
        if pn is not None and _dist_to_shape(solid, pn[0] + pn[1] * distance) > tol:
            raise KernelError(f"the faces cannot be moved by {distance:g} mm (the moved face does not fit its neighbours)")
    others = [f for f in body.faces() if hash(f) not in near]
    for f in others[:: max(1, len(others) // 24)]:
        pn = face_sample(f)
        if pn is not None and _dist_to_shape(solid, pn[0]) > tol:
            raise KernelError(f"moving these faces by {distance:g} mm would disturb faces away from them")
    res_h = {hash(f) for f in topo.faces(solid)}
    names = {}
    for f in body.faces():
        nm = body.names.get(hash(f))
        if nm is None:
            continue
        if hash(f) in res_h:
            names.setdefault(hash(f), nm)
            continue
        for getter in (mo.Modified, mo.Generated):
            try:
                out = list(getter(f))
            except Exception:  # noqa: BLE001
                out = []
            for g in out:
                if g.ShapeType() == TopAbs_FACE and hash(g) in res_h:
                    names.setdefault(hash(g), nm)          # moved and re-trimmed faces keep their names
    name_new_faces(solid, names, f"{fid}/face")
    return body.with_shape(solid, names)


def thicken_faces(faces: list, thickness: float, fid: str) -> Tool:
    """A solid skin over faces: positive thickness grows along the face normals (outward on a solid), negative
    into the part.  Neighbouring faces stay joined, corners are extended to meet."""
    from OCP.BRepOffset import BRepOffset_MakeOffset, BRepOffset_Skin
    from OCP.GeomAbs import GeomAbs_Intersection
    if len(faces) == 1:
        sh = BRepBuilderAPI_Copy(faces[0]).Shape()
    else:
        sew = BRepBuilderAPI_Sewing(1e-6)
        for f in faces:
            sew.Add(f)
        sew.Perform()
        sh = sew.SewedShape()
    mo = BRepOffset_MakeOffset()
    try:
        mo.Initialize(sh, thickness, 1e-6, BRepOffset_Skin, False, False, GeomAbs_Intersection, True)
        mo.MakeOffsetShape()
        ok = mo.IsDone()
    except Exception:  # noqa: BLE001
        ok = False
    sols = solids_of(mo.Shape()) if ok else []
    if not sols or not all(is_valid(x) for x in sols):
        raise KernelError(f"the faces cannot be thickened by {abs(thickness):g} mm (too thick for their curvature, or the "
                          f"faces do not join up)")
    for x in sols:
        if volume(x) < 0:
            x.Reverse()
    shape = sols[0] if len(sols) == 1 else compound(sols)
    return Tool(shape, fresh_names(shape, fid, "thicken"))


def face_sample(face):
    """(point, outward normal) somewhere inside a face, or None."""
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.gp import gp_Pnt2d
    ad = BRepAdaptor_Surface(face)
    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    for fu, fv in ((0.5, 0.5), (0.31, 0.37), (0.71, 0.63), (0.23, 0.77), (0.83, 0.19), (0.5, 0.12), (0.12, 0.5)):
        u, v = u0 + (u1 - u0) * fu, v0 + (v1 - v0) * fv
        try:
            c = BRepClass_FaceClassifier(face, gp_Pnt2d(u, v), 1e-7)
            if c.State() != TopAbs_IN:
                continue
            props = BRepLProp_SLProps(ad, u, v, 1, 1e-7)
            if not props.IsNormalDefined():
                continue
            n = props.Normal()
            nn = np.array([n.X(), n.Y(), n.Z()])
            if face.Orientation() == TopAbs_REVERSED:
                nn = -nn
            q = ad.Value(u, v)
            return np.array([q.X(), q.Y(), q.Z()]), nn
        except Exception:  # noqa: BLE001
            continue
    return None


def _dist_to_shape(shape, p):
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    ex = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(gp_Pnt(*p)).Vertex(), shape)
    ex.Perform()
    return ex.Value() if ex.IsDone() else 1e9


def face_feature_tool(body: Body, faces: list, fid: str):
    """Split off the feature that a set of faces forms (a hole, a pocket, a boss).

    Returns (healed body without the feature, tool solid, "remove" | "add"): applying the tool to the healed body
    gives the original back, so the tool can be moved or patterned first."""
    healed = delete_faces(body, faces, fid)
    try:
        cut = _bool("cut", [healed.shape], [body.shape])         # what a hole / pocket had removed
        add = _bool("cut", [body.shape], [healed.shape])         # what a boss had added
    except KernelError as e:
        raise KernelError("could not isolate the shape of these faces") from e
    v_cut, v_add = volume(cut.Shape()) if solids_of(cut.Shape()) else 0.0, volume(add.Shape()) if solids_of(add.Shape()) else 0.0
    if v_cut < 1e-9 and v_add < 1e-9:
        raise KernelError("these faces do not form a hole, pocket or boss")
    if v_cut > 1e-9 and v_add > 1e-9:
        raise KernelError("these faces add material in one place and remove it in another: select one hole, pocket or boss at a time")
    op, bop, src = ("remove", cut, healed) if v_cut > 0 else ("add", add, body)
    shape = bop.Shape()
    sols = solids_of(shape)
    shape = sols[0] if len(sols) == 1 else compound(sols)
    # the tool's faces that came from the selected faces keep their names
    names_in = dict(body.names)
    names = propagate(names_in, body.faces(), bop, shape)
    name_new_faces(shape, names, f"{fid}/face")
    return healed, Tool(shape, names), op


def transform_body(body: Body, T: np.ndarray, new_id: str | None = None) -> Body:
    mk = BRepBuilderAPI_Transform(body.shape, gp_trsf(T), True)
    res = mk.Shape()
    names = {}
    for f in body.faces():
        nm = body.names.get(hash(f))
        m = mk.ModifiedShape(f)
        names[hash(m)] = nm
    b = body.with_shape(res, names)
    if new_id:
        b = replace(b, id=new_id)
    return b


def transform_tool(tool: Tool, T: np.ndarray) -> Tool:
    mk = BRepBuilderAPI_Transform(tool.shape, gp_trsf(T), True)
    res = mk.Shape()
    names = {}
    for f in tool.faces():
        names[hash(mk.ModifiedShape(f))] = tool.names.get(hash(f), "?")
    return Tool(res, names)


def split_body(body: Body, plane: Plane, fid: str, keep="both"):
    """Split by an (infinite) plane. Returns list of bodies (first keeps the id)."""
    sp = BRepAlgoAPI_Splitter()
    big = BRepBuilderAPI_MakeFace(plane.gp_pln(), -1e5, 1e5, -1e5, 1e5).Face()
    sp.SetArguments(_list([body.shape]))
    sp.SetTools(_list([big]))
    sp.Build()
    if not sp.IsDone():
        raise KernelError("split failed")
    res = sp.Shape()
    names = propagate(body.names, body.faces(), sp, res)
    sols = solids_of(res)
    out = []
    for s in sols:
        c = np.array(mass_props(s)["com"])
        side = (c - plane.origin) @ plane.normal
        if keep == "front" and side < 0:
            continue
        if keep == "back" and side > 0:
            continue
        nm = {hash(f): names[hash(f)] for f in topo.faces(s) if hash(f) in names}
        name_new_faces(s, nm, f"{fid}/split")
        out.append((s, nm))
    return out


# --------------------------------------------------------------------------- primitives (tools)
def box_tool(plane: Plane, x0, y0, x1, y1, z0, z1, fid) -> Tool:
    pts = [plane.to_world(x0, y0, z0), plane.to_world(x1, y0, z0), plane.to_world(x1, y1, z0), plane.to_world(x0, y1, z0)]
    f = polygon_face(pts)
    t = prism([f], plane.normal * (z1 - z0), fid)
    return t


def polygon_face(pts3d: list):
    mk = BRepBuilderAPI_MakePolygon()
    for p in pts3d:
        mk.Add(gp_Pnt(*p))
    mk.Close()
    return BRepBuilderAPI_MakeFace(mk.Wire(), True).Face()


def polygon_face_2d(plane: Plane, pts2d: list, z=0.0):
    return polygon_face([plane.to_world(x, y, z) for x, y in pts2d])


def circle_face(plane: Plane, cx, cy, r, z=0.0):
    c = plane.to_world(cx, cy, z)
    ax = gp_Ax2(gp_Pnt(*c), gp_Dir(*plane.normal), gp_Dir(*plane.x))
    e = BRepBuilderAPI_MakeEdge(gp_Circ(ax, r)).Edge()
    w = BRepBuilderAPI_MakeWire(e).Wire()
    return BRepBuilderAPI_MakeFace(w, True).Face()


def regular_polygon_2d(sides: int, corner, center=(0.0, 0.0)):
    """Vertices of a regular polygon given its first corner (2D), like FeatureScript skRegularPolygon."""
    cx, cy = center
    vx, vy = corner[0] - cx, corner[1] - cy
    out = []
    for i in range(sides):
        a = 2 * math.pi * i / sides
        out.append((cx + vx * math.cos(a) - vy * math.sin(a), cy + vx * math.sin(a) + vy * math.cos(a)))
    return out


def cylinder_tool(axis: Axis, radius, length, fid, role="hole", xdir=None) -> Tool:
    """xdir: where the cylinder's seam line goes (put it on a side that will be cut away to keep faces whole)."""
    ax = gp_Ax2(gp_Pnt(*axis.origin), gp_Dir(*axis.dir)) if xdir is None else \
        gp_Ax2(gp_Pnt(*axis.origin), gp_Dir(*axis.dir), gp_Dir(*unit(xdir)))
    s = BRepPrimAPI_MakeCylinder(ax, radius, length).Shape()
    return Tool(s, fresh_names(s, fid, role))


def cone_tool(axis: Axis, r1, r2, length, fid, role="cone") -> Tool:
    ax = gp_Ax2(gp_Pnt(*axis.origin), gp_Dir(*axis.dir))
    s = BRepPrimAPI_MakeCone(ax, r1, r2, length).Shape()
    return Tool(s, fresh_names(s, fid, role))


def fuse_tools(tools: list, fid) -> Tool:
    if len(tools) == 1:
        return tools[0]
    names = {}
    for t in tools:
        names.update(t.names)
    return _merge_tools([t.shape for t in tools], names, fid)


def cut_tool(a: Tool, b: Tool, fid) -> Tool:
    op = _bool("cut", [a.shape], [b.shape])
    res = op.Shape()
    names_in = dict(a.names)
    names_in.update(b.names)
    names = propagate(names_in, a.faces() + b.faces(), op, res)
    name_new_faces(res, names, f"{fid}/new")
    return Tool(res, names)


def common_tool(a: Tool, shape, fid) -> Tool:
    op = _bool("common", [a.shape], [shape])
    res = op.Shape()
    names = propagate(dict(a.names), a.faces(), op, res)
    name_new_faces(res, names, f"{fid}/new")
    return Tool(res, names)


# --------------------------------------------------------------------------- analysis helpers
def edge_convexity(body: Body, edge, ef=None) -> str:
    """'convex' | 'concave' | 'smooth' | 'boundary' for an edge of a solid."""
    ef = ef or body.edge_faces()
    fs = ef.get(hash(edge), [])
    if len(fs) != 2:
        return "boundary"
    ad = BRepAdaptor_Curve(edge)
    um = (ad.FirstParameter() + ad.LastParameter()) / 2
    p = gp_Pnt()
    t = gp_Vec()
    ad.D1(um, p, t)
    if t.Magnitude() < 1e-12:
        return "smooth"
    tv = unit([t.X(), t.Y(), t.Z()])
    n = [face_normal_at(f, p) for f in fs]
    if n[0] is None or n[1] is None:
        return "smooth"
    # direction pointing into face 0 (away from the edge), in face 0's tangent plane
    f0 = fs[0]
    b0 = np.cross(n[0], tv)
    # make b0 point into the face: test a nearby point
    eps = 1e-3 * max(1.0, _edge_len(edge))
    if not _point_on_face(f0, np.array([p.X(), p.Y(), p.Z()]) + b0 * eps):
        b0 = -b0
    s = float(b0 @ n[1])
    if abs(s) < 1e-6:
        return "smooth"
    return "convex" if s < 0 else "concave"


def _edge_len(edge):
    p = GProp_GProps()
    BRepGProp.LinearProperties_s(edge, p)
    return p.Mass()


def face_normal_at(face, pnt):
    """Outward normal of a solid's face at the point of the face closest to pnt."""
    from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
    surf = BRep_Tool.Surface_s(face)
    if not isinstance(pnt, gp_Pnt):
        pnt = gp_Pnt(*pnt)
    try:
        pr = GeomAPI_ProjectPointOnSurf(pnt, surf)
        u, v = pr.LowerDistanceParameters()
    except Exception:  # noqa: BLE001
        return None
    ad = BRepAdaptor_Surface(face)
    props = BRepLProp_SLProps(ad, u, v, 1, 1e-7)
    if not props.IsNormalDefined():
        return None
    n = props.Normal()
    nn = np.array([n.X(), n.Y(), n.Z()])
    return -nn if face.Orientation() == TopAbs_REVERSED else nn


def _point_on_face(face, p, tol=1e-4):
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    ex = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(gp_Pnt(*p)).Vertex(), face)
    ex.Perform()
    return ex.IsDone() and ex.Value() < tol


def ray_hits(shape, origin, direction, max_dist=1e6):
    """Intersections of a ray with a shape's faces: sorted list of (distance, face, point)."""
    from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
    from OCP.gp import gp_Lin
    it = IntCurvesFace_ShapeIntersector()
    it.Load(shape, 1e-6)
    it.Perform(gp_Lin(gp_Pnt(*origin), gp_Dir(*unit(direction))), 0.0, max_dist)
    out = []
    for i in range(1, it.NbPnt() + 1):
        p = it.Pnt(i)
        out.append((it.WParameter(i), it.Face(i), [p.X(), p.Y(), p.Z()]))
    out.sort(key=lambda h: h[0])
    return out


def section_edges(shape, plane: Plane):
    """Edges where a plane cuts the shape."""
    s = BRepAlgoAPI_Section(shape, plane.gp_pln(), False)
    s.Approximation(False)
    s.Build()
    return topo.edges(s.Shape()) if s.IsDone() else []


def interference(a, b):
    """Common volume of two solids (0 when they just touch)."""
    try:
        op = _bool("common", [a], [b])
        return volume(op.Shape())
    except KernelError:
        return 0.0


# --------------------------------------------------------------------------- tessellation
def tessellate(shape, lin_defl=None, ang_defl=0.35):
    """Triangles + edge polylines for display.

    Returns dict: positions (N,3) f32, normals (N,3) f32, indices (M,3) u32, face_ids (M,) u32,
    edge_positions (K,3) f32 line-segment endpoints (pairs), edge_ids (K/2,) u32, vertex list."""
    bb = bbox(shape)
    if bb is None:
        return None
    diag = float(np.linalg.norm(np.array(bb[1]) - np.array(bb[0])))
    if lin_defl is None:
        lin_defl = max(diag * 0.0006, 0.002)
    BRepMesh_IncrementalMesh(shape, lin_defl, False, ang_defl, True)
    P, N, I, FID = [], [], [], []
    base = 0
    faces = topo.faces(shape)
    face_tri = {}
    for fi, f in enumerate(faces):
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(f, loc)
        if tri is None:
            continue
        n, m = tri.NbNodes(), tri.NbTriangles()
        if n == 0 or m == 0:
            continue
        tr = loc.Transformation()
        ident = loc.IsIdentity()
        pts = np.empty((n, 3))
        for i in range(n):
            p = tri.Node(i + 1)
            if not ident:
                p = p.Transformed(tr)
            pts[i] = (p.X(), p.Y(), p.Z())
        tris = np.empty((m, 3), np.int64)
        for i in range(m):
            tris[i] = tri.Triangle(i + 1).Get()
        tris -= 1
        rev = f.Orientation() == TopAbs_REVERSED
        if rev:
            tris = tris[:, [0, 2, 1]]
        nrm = _face_normals(f, tri, pts, tris, rev, n, tr if not ident else None)
        P.append(pts)
        N.append(nrm)
        I.append(tris + base)
        FID.append(np.full(m, fi, np.uint32))
        face_tri[fi] = (tri, loc, base)
        base += n
    if not P and not topo.edges(shape):
        return None
    if not P:       # a curve body (helix): no triangles, only its edges
        out = {"positions": np.zeros((0, 3), np.float32), "normals": np.zeros((0, 3), np.float32),
               "indices": np.zeros((0, 3), np.uint32), "face_ids": np.zeros(0, np.uint32), "bbox": bb}
    else:
        out = {
            "positions": np.concatenate(P).astype(np.float32),
            "normals": np.concatenate(N).astype(np.float32),
            "indices": np.concatenate(I).astype(np.uint32),
            "face_ids": np.concatenate(FID),
            "bbox": bb,
        }
    # edges: polyline on the triangulation of one adjacent face (matches the mesh exactly)
    EP, EID = [], []
    edges = topo.edges(shape)
    m = _AncMap()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, m)
    fmap = topo.face_index_map(shape)
    for ei, e in enumerate(edges):
        pts = None
        idx = m.FindIndex(e)
        if idx > 0:
            for f in m.FindFromIndex(idx):
                fi = fmap.FindIndex(f) - 1
                if fi not in face_tri:
                    continue
                tri, loc, _ = face_tri[fi]
                poly = BRep_Tool.PolygonOnTriangulation_s(e, tri, loc)
                if poly is None:
                    continue
                nn = poly.NbNodes()
                tr = loc.Transformation()
                ident = loc.IsIdentity()
                pts = np.empty((nn, 3))
                for k in range(nn):
                    p = tri.Node(poly.Node(k + 1))
                    if not ident:
                        p = p.Transformed(tr)
                    pts[k] = (p.X(), p.Y(), p.Z())
                break
        if pts is None:
            pts = _discretize_edge(e, lin_defl)
        if pts is None or len(pts) < 2:
            continue
        seg = np.empty((2 * (len(pts) - 1), 3))
        seg[0::2] = pts[:-1]
        seg[1::2] = pts[1:]
        EP.append(seg)
        EID.append(np.full(len(pts) - 1, ei, np.uint32))
    out["edge_positions"] = np.concatenate(EP).astype(np.float32) if EP else np.zeros((0, 3), np.float32)
    out["edge_ids"] = np.concatenate(EID) if EID else np.zeros(0, np.uint32)
    out["vertices"] = np.array([vertex_point(v) for v in topo.vertices(shape)], np.float32).reshape(-1, 3)
    return out


def _face_normals(face, tri, pts, tris, rev, n, tr):
    try:
        if not tri.HasNormals():
            tri.ComputeNormals()
        nrm = np.empty((n, 3))
        for i in range(n):
            d = tri.Normal(i + 1)
            nrm[i] = (d.X(), d.Y(), d.Z())
        if tr is not None:
            R = np.array([[tr.Value(r, c) for c in (1, 2, 3)] for r in (1, 2, 3)])
            nrm = nrm @ R.T
        if rev:
            nrm = -nrm
        bad = np.linalg.norm(nrm, axis=1) < 0.5
        if bad.any():
            raise ValueError
        return nrm
    except Exception:  # noqa: BLE001
        nrm = np.zeros((n, 3))
        a, b, c = pts[tris[:, 0]], pts[tris[:, 1]], pts[tris[:, 2]]
        fn = np.cross(b - a, c - a)
        for k in range(3):
            np.add.at(nrm, tris[:, k], fn)
        ln = np.linalg.norm(nrm, axis=1, keepdims=True)
        ln[ln < 1e-12] = 1
        return nrm / ln


def _discretize_edge(edge, defl):
    from OCP.GCPnts import GCPnts_TangentialDeflection
    try:
        ad = BRepAdaptor_Curve(edge)
        d = GCPnts_TangentialDeflection(ad, 0.2, defl)
        return np.array([[d.Value(i + 1).X(), d.Value(i + 1).Y(), d.Value(i + 1).Z()] for i in range(d.NbPoints())])
    except Exception:  # noqa: BLE001
        return None


def tessellate_edges(edges: list, defl=0.05):
    """Polylines for loose edges (sketch curves)."""
    out = []
    for e in edges:
        p = _discretize_edge(e, defl)
        if p is not None and len(p) >= 2:
            out.append(p.astype(np.float32))
    return out
