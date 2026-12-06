"""Loft with guide curves.

OpenCascade has no guided loft, so the skin is built in patches: the guides cut every profile into runs, and each
strip between two neighbouring guides becomes one fitted patch bounded by the two guides and the two end profiles,
passing through the profiles in between (`_surf.fill_patch`, the same fit Fill uses).  The patches are sewn into the
skin, and flat end caps close a solid.  The guides and the profiles lie on the result to the fit tolerance (about
1e-4 of the size); between the guides the shape is the smoothest surface through those curves."""
from __future__ import annotations

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_CompCurve
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace
from OCP.BRepTools import BRepTools_WireExplorer
from OCP.GCPnts import GCPnts_AbscissaPoint
from OCP.TopAbs import TopAbs_REVERSED, TopAbs_VERTEX
from OCP.TopoDS import TopoDS

from .. import kernel as K
from .. import topo
from . import _surf as S


def _travel(wire):
    """[(edge, length, reversed)] in the order the wire is walked."""
    out = []
    we = BRepTools_WireExplorer(TopoDS.Wire(wire))
    while we.More():
        e = we.Current()
        out.append((e, S.edge_length(e), e.Orientation() == TopAbs_REVERSED))
        we.Next()
    return out


def _position(wire, point):
    """(arc length along the wire of its point nearest to `point`, distance)."""
    cc = BRepAdaptor_CompCurve(TopoDS.Wire(wire), False)
    u0, u1 = cc.FirstParameter(), cc.LastParameter()
    p = np.asarray(point, float)

    def dist(u):
        q = cc.Value(float(u))
        return float(np.linalg.norm(np.array([q.X(), q.Y(), q.Z()]) - p))
    us = np.linspace(u0, u1, 401)
    ds = [dist(u) for u in us]
    k = int(np.argmin(ds))
    lo, hi = us[max(k - 1, 0)], us[min(k + 1, 400)]
    for _ in range(80):                                  # golden-section refinement
        m1, m2 = lo + 0.382 * (hi - lo), lo + 0.618 * (hi - lo)
        if dist(m1) < dist(m2):
            hi = m2
        else:
            lo = m1
    u = 0.5 * (lo + hi)
    return float(GCPnts_AbscissaPoint.Length_s(cc, u0, u, 1e-9)), dist(u)


def _sub_wire(wire, sa, sb, total, closed):
    """Edges of the wire between arc lengths sa and sb (walking forward; wraps round a closed wire when sb < sa)."""
    if sb < sa - 1e-9:
        if not closed:
            sa, sb = sb, sa
        else:
            sb += total
    edges = []
    travel = _travel(wire)
    pos = 0.0
    for _ in range(2 if closed else 1):
        for e, ln, rev in travel:
            a, b = max(sa, pos), min(sb, pos + ln)
            if b - a > 1e-7:
                if a <= pos + 1e-9 and b >= pos + ln - 1e-9:
                    edges.append(e)
                else:
                    ad = BRepAdaptor_Curve(e)
                    f, l = ad.FirstParameter(), ad.LastParameter()
                    start, sgn = (l, -1.0) if rev else (f, 1.0)

                    def par(s):
                        if s <= 1e-9:
                            return start
                        if s >= ln - 1e-9:
                            return f if rev else l
                        ap = GCPnts_AbscissaPoint(ad, sgn * s, start)
                        return ap.Parameter()
                    ua, ub = par(a - pos), par(b - pos)
                    c = BRep_Tool.Curve_s(e, 0.0, 1.0)
                    edges.append(BRepBuilderAPI_MakeEdge(c, min(ua, ub), max(ua, ub)).Edge())
            pos += ln
    if not edges:
        raise K.KernelError("two guide curves touch a profile at the same place")
    return edges


def _guide_run(guide, pa, pb):
    """The part of a guide between its points nearest to pa and pb."""
    sa, _ = _position(guide, pa)
    sb, _ = _position(guide, pb)
    total = S.wire_length(guide)
    return _sub_wire(guide, min(sa, sb), max(sa, sb), total, False)


def _samples(edges, start_near, n):
    """n points evenly along a run of edges, starting from the end nearer to `start_near`."""
    w = S.one_wire(list(edges), None, "profile")
    pts = np.array([p for p, _ in S.wire_eval(w, n)[0]])
    if np.linalg.norm(pts[-1] - start_near) < np.linalg.norm(pts[0] - start_near):
        pts = pts[::-1]
    return pts


def _morph_grid(run0, run1, side_a, side_b, ts, n=41):
    """Points [len(ts)][n] across a strip at stations ts (0..1 along it): the two end runs, each scaled and turned to
    span between the two side curves there, blended.  Row 0 lies on run0, the last row on run1."""
    ga = _samples(side_a, S.centroid(K.compound(list(run0))), 201)
    gb = _samples(side_b, S.centroid(K.compound(list(run0))), 201)
    p0 = _samples(run0, ga[0], n)
    p1 = _samples(run1, ga[-1], n)
    rows = []
    for t in ts:
        a, b = ga[int(round(t * 200))], gb[int(round(t * 200))]
        tc = b - a

        def fit(P):
            c = P[-1] - P[0]
            if np.linalg.norm(c) < 1e-9 or np.linalg.norm(tc) < 1e-9:
                raise K.KernelError("two guide curves touch a profile at the same place")
            R = S._rot_between(c, tc)
            return a + (P - P[0]) @ R.T * float(np.linalg.norm(tc) / np.linalg.norm(c))
        rows.append((1 - t) * fit(p0) + t * fit(p1))
    return np.array(rows)


def guided_loft(sections, guides, fid, solid: bool) -> K.Tool:
    if any(w.ShapeType() == TopAbs_VERTEX for w in sections):
        raise K.KernelError("a loft with guide curves cannot end in a point")
    secs = [TopoDS.Wire(w) for w in sections]
    closed = [BRep_Tool.IsClosed_s(w) or S.wire_ends(w)[2] for w in secs]
    if any(closed) and not all(closed):
        raise K.KernelError("the loft profiles must be all open or all closed")
    closed = closed[0]
    if solid and not closed:
        raise K.KernelError("a solid loft needs closed profiles")
    totals = [S.wire_length(w) for w in secs]
    size = max(totals)
    tol = 1e-4 * size + 1e-4
    # where each guide touches each profile: arc length along the profile, and the 3D point
    touch = []                                           # touch[g][k] = (s, point)
    for g in guides:
        row = []
        for k, w in enumerate(secs):
            from OCP.BRepExtrema import BRepExtrema_DistShapeShape
            ex = BRepExtrema_DistShapeShape(g, w)
            ex.Perform()
            if not ex.IsDone() or ex.Value() > tol:
                raise K.KernelError(f"a guide curve does not touch profile {k + 1} (every guide must meet every profile)")
            q = ex.PointOnShape2(1)
            pt = np.array([q.X(), q.Y(), q.Z()])
            row.append((_position(w, pt)[0], pt))
        touch.append(row)
    guides = list(guides)
    first, last = secs[0], secs[-1]
    patches = []
    ns = len(secs)

    def run_of(k, ga, gb, mid_hint=None):
        """Edges of profile k from guide ga to guide gb, on the side that matches profile 0's forward run."""
        sa, sb = touch[ga][k][0], touch[gb][k][0]
        fwd = _sub_wire(secs[k], sa, sb, totals[k], closed)
        if not closed or mid_hint is None:
            return fwd
        back = _sub_wire(secs[k], sb, sa, totals[k], closed)
        cf, cb = S.centroid(K.compound(fwd)), S.centroid(K.compound(back))
        return fwd if np.linalg.norm(cf - mid_hint) <= np.linalg.norm(cb - mid_hint) else back

    def runs(ga, gb):
        """The run of every profile between two guides (profile 0 walked forward from ga to gb)."""
        e0 = run_of(0, ga, gb)
        hint = S.centroid(K.compound(e0)) - S.centroid(first)
        return [e0] + [run_of(k, ga, gb, S.centroid(secs[k]) + hint) for k in range(1, ns)]

    def guide_part(g, k):
        """The guide between profile k and profile k + 1."""
        return _guide_run(guides[g], touch[g][k][1], touch[g][k + 1][1])

    def guide_edges(g):
        return _guide_run(guides[g], touch[g][0][1], touch[g][-1][1])

    def add_guide(curve_pts_per_section, wire):
        guides.append(wire)
        touch.append([(_position(secs[k], curve_pts_per_section[k])[0], np.asarray(curve_pts_per_section[k])) for k in range(ns)])

    def middle_guide(ga, gb):
        """A made-up guide half way between two guides, following how they swell (so a wide strip can be halved)."""
        rr = runs(ga, gb)
        pts, on_sec = [], []
        ts = np.linspace(0.0, 1.0, 9)
        for k in range(ns - 1):
            grid = _morph_grid(rr[k], rr[k + 1], guide_part(ga, k), guide_part(gb, k), ts)
            mid = grid[:, grid.shape[1] // 2]
            on_sec.append(mid[0])
            pts += list(mid[:-1] if k < ns - 2 else mid)
        on_sec.append(pts[-1])
        add_guide(on_sec, S.wire_of([S.spline_through(pts)]))

    def strip(ga, gb, side_a, side_b, rr):
        inner = []
        for k in range(1, ns - 1):
            inner += rr[k]
        if ga is not None:
            for k in range(ns - 1):
                try:
                    grid = _morph_grid(rr[k], rr[k + 1], guide_part(ga, k), guide_part(gb, k), (0.25, 0.5, 0.75))
                    inner += [S.spline_through(list(row)) for row in grid]
                except K.KernelError:
                    pass
        boundary = [(e, None, 0) for e in rr[0] + side_b + rr[-1] + side_a]
        return S.fill_patch(boundary, fid, (), inner, role="side")
    if closed:
        if len(guides) == 1:
            # one guide: a second one opposite it, mirrored through the middle of the profiles (the loft swells evenly)
            g = guides[0]
            cents = [S.centroid(BRepBuilderAPI_MakeFace(w, True).Face()) if S.wire_plane(w) is not None else S.centroid(w) for w in secs]
            gp = _samples(guide_edges(0), touch[0][0][1], 33)
            cum = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(gp, axis=0), axis=1))])
            sk = [0.0] + [_position(S.wire_of(guide_edges(0)) if len(guide_edges(0)) == 1 else S.one_wire(guide_edges(0)),
                                    touch[0][k][1])[0] for k in range(1, ns)]
            sk = sorted(sk)
            sk = [x / sk[-1] for x in sk] if sk[-1] > 1e-12 else sk          # both as fractions of the guide's length
            cum = cum / cum[-1]
            mirrored = []
            for q, sdist in zip(gp, cum):
                k = max(0, min(ns - 2, int(np.searchsorted(sk, sdist, side="right")) - 1))
                f = 0.0 if sk[k + 1] - sk[k] < 1e-12 else min(1.0, max(0.0, (sdist - sk[k]) / (sk[k + 1] - sk[k])))
                c = (1 - f) * cents[k] + f * cents[k + 1]
                mirrored.append(2 * c - q)
            on_sec = [2 * cents[k] - touch[0][k][1] for k in range(ns)]
            add_guide(on_sec, S.wire_of([S.spline_through(mirrored)]))
        # no strip may wrap far round the profile (a fitted patch cannot): halve the widest until all are narrow
        for _ in range(8):
            order = sorted(range(len(guides)), key=lambda x: touch[x][0][0])
            n = len(order)
            gaps = [((touch[order[(i + 1) % n]][0][0] - touch[order[i]][0][0]) % totals[0]) / totals[0] for i in range(n)]
            if n == 2 and abs(gaps[0]) < 1e-12:
                gaps = [0.5, 0.5]
            w = int(np.argmax(gaps))
            if gaps[w] <= 0.3:
                break
            middle_guide(order[w], order[(w + 1) % n])
        order = sorted(range(len(guides)), key=lambda x: touch[x][0][0])
        n = len(order)
        for i in range(n):
            ga, gb = order[i], order[(i + 1) % n]
            patches.append(strip(ga, gb, guide_edges(ga), guide_edges(gb), runs(ga, gb)))
    else:
        # open profiles: one patch; its sides are the guides at the profile ends, or curves through the ends
        def side(at_end):
            for g in range(len(guides)):
                if all(abs(touch[g][k][0] - (totals[k] if at_end else 0.0)) < tol * 10 for k in range(ns)):
                    return guide_edges(g), g
            pts = [S.wire_ends(w)[1 if at_end else 0] for w in secs]
            from OCP.gp import gp_Pnt
            e = S.spline_through(pts) if len(pts) > 2 else BRepBuilderAPI_MakeEdge(gp_Pnt(*pts[0]), gp_Pnt(*pts[1])).Edge()
            return [e], None
        sa, ga = side(False)
        sb, gb = side(True)
        inner = []
        for g in range(len(guides)):
            if g not in (ga, gb):
                inner += guide_edges(g)
        for w in secs[1:-1]:
            inner += topo.edges(w)
        boundary = [(e, None, 0) for e in topo.edges(first) + sb + topo.edges(last) + sa]
        patches.append(S.fill_patch(boundary, fid, (), inner, role="side"))
    parts = [(t.shape, {hash(f): f"{fid}/side/{i}" for f in topo.faces(t.shape)}) for i, t in enumerate(patches)]
    sew_tol = max(1e-3, 2e-4 * size)
    if len(parts) == 1 and not solid:
        sh, names = parts[0]
        return K.Tool(sh, dict(names))
    if solid:
        for w, role in ((first, "start"), (last, "end")):
            try:
                f = BRepBuilderAPI_MakeFace(w, True).Face()
            except Exception as e:  # noqa: BLE001
                raise K.KernelError("a profile is not flat, so the loft cannot be capped into a solid") from e
            parts.append((f, {hash(f): f"{fid}/{role}"}))
    sh, names, free = S.sew_named(parts, sew_tol, fid, "side")
    if not solid:
        return K.Tool(sh, names)
    body = S.solid_from_closed(sh)
    if body is None:
        raise K.KernelError("the guided loft did not close into a solid (do the guide curves cross each other?)")
    nm = {hash(f): names[hash(f)] for f in topo.faces(body) if hash(f) in names}
    K.name_new_faces(body, nm, f"{fid}/side")
    return K.Tool(body, nm)
