"""Timing of the things a user waits for.  Run on a quiet machine:  .venv/bin/python tools/bench.py [--fea]"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from anvil import feature, kernel as K  # noqa: E402
from anvil.document import Document  # noqa: E402
from anvil.engine import Engine, run_query, make_ref  # noqa: E402
from tests.test_core import rect  # noqa: E402

feature.load_builtin()


def face_ref(eng, d, q):
    r = eng.regen(d.data)
    f = run_query(r["state"], {"t": "q", "kind": "face", **q})[0]
    idx = [hash(x) for x in f.body.faces()].index(hash(f.face))
    return make_ref(r["state"], "face", f.body.id, idx)


def bracket():
    d, eng = Document(), Engine()
    d.set_variable("w", "60 mm")
    d.set_variable("t", "6 mm")
    E, C = rect("#w", "40 mm", -30, -20)
    sk = d.add_feature("sketch", {"plane": [{"t": "plane", "id": "top"}], "entities": E, "constraints": C})
    ex = d.add_feature("extrude", {"profile": [{"t": "sketch", "id": sk}], "depth": "#t", "op": "new"})
    E2, C2 = rect("#t", "40 mm", -30, -20)
    sk2 = d.add_feature("sketch", {"plane": [{"t": "plane", "id": "top"}], "entities": E2, "constraints": C2})
    d.add_feature("extrude", {"profile": [{"t": "sketch", "id": sk2}], "depth": "36 mm", "op": "add"})
    d.add_feature("fillet", {"edges": [{"t": "q", "kind": "edge", "parallel": "y", "convexity": "concave"}], "radius": "5 mm"})
    d.add_feature("fillet", {"edges": [{"t": "q", "kind": "edge", "parallel": "z", "at": "max x"}], "radius": "8 mm"})
    top = face_ref(eng, d, {"normal": "+z", "at": "min z", "created_by": ex})
    sk3 = d.add_feature("sketch", {"plane": [top], "entities": {"a": {"type": "point", "x": 12, "y": -10}, "b": {"type": "point", "x": 12, "y": 10}}, "constraints": []})
    d.add_feature("hole", {"at": [{"t": "skpoint", "sketch": sk3, "id": "a"}, {"t": "skpoint", "sketch": sk3, "id": "b"}], "size": "M5", "kind": "counterbore"})
    wall = face_ref(eng, d, {"normal": "-x"})
    sk4 = d.add_feature("sketch", {"plane": [wall], "entities": {"n1": {"type": "point", "x": -10, "y": 24}, "n2": {"type": "point", "x": 10, "y": 24}}, "constraints": []})
    d.add_feature("hole", {"at": [{"t": "skpoint", "sketch": sk4, "id": "n1"}, {"t": "skpoint", "sketch": sk4, "id": "n2"}], "size": "M3", "fit": "tap",
                           "end": "blind", "depth": "8 mm"})
    return d, ex


def t(fn, n=1):
    best = 1e9
    for _ in range(n):
        t0 = time.perf_counter()
        out = fn()
        best = min(best, time.perf_counter() - t0)
    return best * 1e3, out


def main():
    d, ex = bracket()
    ms, r = t(lambda: Engine().regen(d.data), 3)
    print(f"bracket (10 features, fillets, counterbored and tapped holes): full rebuild           {ms:7.1f} ms")
    per = sorted(((res.ms, fid) for fid, res in r["results"].items()), reverse=True)[:3]
    print("   slowest features: " + ", ".join(f"{next(f['type'] for f in d.features if f['id'] == fid)} {m:.1f} ms" for m, fid in per))
    eng = Engine()
    eng.regen(d.data)
    d.update_feature(d.features[-1]["id"], {"depth": "9 mm"})
    ms, _ = t(lambda: eng.regen(d.data))
    print(f"   change the last feature (hole depth):                                       {ms:7.1f} ms")
    d.set_variable("w", "75 mm")
    ms, r = t(lambda: eng.regen(d.data))
    print(f"   change variable #w (everything rebuilds):                                   {ms:7.1f} ms")
    ms, _ = t(lambda: eng.regen(d.data))
    print(f"   nothing changed (cache):                                                    {ms:7.2f} ms")
    body = list(r["state"].bodies.values())[0]
    ms, m = t(lambda: K.tessellate(body.shape), 3)
    print(f"   display mesh ({len(m['indices'])} triangles):                                              {ms:7.1f} ms")

    # many holes in one feature
    d2, eng2 = Document(), Engine()
    E, C = rect(240, 30)
    sk = d2.add_feature("sketch", {"plane": [{"t": "plane", "id": "top"}], "entities": E, "constraints": C})
    d2.add_feature("extrude", {"profile": [{"t": "sketch", "id": sk}], "depth": "8 mm", "op": "new"})
    top = face_ref(eng2, d2, {"normal": "+z"})
    pts = {f"c{i}": {"type": "point", "x": 10 + 10 * i, "y": 15} for i in range(23)}
    sk2 = d2.add_feature("sketch", {"plane": [top], "entities": pts, "constraints": []})
    n = d2.add_feature("hole", {"at": [{"t": "skpoint", "sketch": sk2, "id": f"c{i}"} for i in range(23)], "size": "M3", "kind": "counterbore"})
    ms, r = t(lambda: eng2.regen(d2.data))
    print(f"23 M3 counterbored holes in one feature:                                       {r['results'][n].ms:7.1f} ms  ({r['results'][n].status})")

    # sketch solve
    from anvil.sketch import solver
    E, C = {}, []
    for i in range(40):                       # 40 rectangles = 160 lines, 320 constraints
        e, c = rect(10 + i, 5 + i, i * 3.0, i * 2.0)
        E.update({f"{k}_{i}": ({**v, "a": f"{v['a']}_{i}", "b": f"{v['b']}_{i}"} if v["type"] == "line" else v) for k, v in e.items()})
        for cc in c:
            cc = dict(cc, id=f"{cc['id']}_{i}")
            for key in ("a", "b"):
                if key in cc and cc[key] != "O":
                    cc[key] = f"{cc[key]}_{i}"
            C.append(cc)
    ms, res = t(lambda: solver.solve(E, C, {}), 3)
    print(f"sketch solve, {sum(1 for e in E.values() if e['type'] == 'line')} lines / {len(C)} constraints (with DOF analysis):                {ms:7.1f} ms  (ok={res['ok']}, dof={res['dof']})")
    pid = "p3_0"
    ms, res = t(lambda: solver.solve(res["entities"], [c for c in C if c["id"] != "c7_0"], {}, drag={"point": pid, "to": [30, 12]}, analyse=False), 3)
    print(f"   one drag step in that sketch:                                               {ms:7.1f} ms")

    if "--fea" in sys.argv:
        from anvil.fea.mesh import mesh_bodies
        from anvil.fea.structural import solve_static
        from anvil.fea.materials import get_material
        d3, _ = bracket()
        st = Engine().regen(d3.data)["state"]
        b = list(st.bodies.values())[0]
        fix = [i for i, f in enumerate(b.faces()) if (K.face_info(f).get("normal") or [0, 0, 0])[0] < -0.99]
        load = [i for i, f in enumerate(b.faces()) if K.face_info(f)["type"] == "cylinder" and "hole" in b.face_name(f)]
        for label, target in (("draft", 8000), ("standard", 22000), ("fine", 70000)):
            t0 = time.perf_counter()
            mesh = mesh_bodies([b.shape], target_tets=target)
            tm = time.perf_counter() - t0
            t0 = time.perf_counter()
            res = solve_static(mesh, [get_material("PETG")], [{"type": "fixed", "faces": [[0, i] for i in fix]}],
                               [{"type": "force", "faces": [[0, i] for i in load], "vector": [0, 0, -50]}])
            ts = time.perf_counter() - t0
            print(f"stress study, {label:8s}: {mesh.n_tets:6d} tets, {res['dofs']:7d} DOF: mesh {tm:5.1f} s + solve {ts:5.1f} s   max {res['max_von_mises']:.2f} MPa, tip {res['max_disp']:.3f} mm")


if __name__ == "__main__":
    main()
