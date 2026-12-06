"""Build a demo bracket through the HTTP API (the same calls the UI and Claude make).

    .venv/bin/python examples/demo_bracket.py [http://127.0.0.1:8150] [--save] [--study]

--save keeps the document in the Anvil document folder (otherwise it is a scratch document).
--study also assigns PETG, adds a stress study (wall fixed, 50 N on the holes) and solves it.
"""
import json
import sys
import urllib.error
import urllib.request

URL = next((a for a in sys.argv[1:] if a.startswith("http")), "http://127.0.0.1:8150")


def post(path, body):
    r = urllib.request.Request(URL + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
    try:
        return json.load(urllib.request.urlopen(r))
    except urllib.error.HTTPError as e:
        print("HTTP", e.code, e.read().decode())
        raise


def op(op_name, **args):
    return post("/api/op", {"op": op_name, "args": args})


def rect(w, h, x0=0, y0=0):
    E = {"p1": {"type": "point", "x": x0, "y": y0}, "p2": {"type": "point", "x": x0 + 1, "y": y0}, "p3": {"type": "point", "x": x0 + 1, "y": y0 + 1},
         "p4": {"type": "point", "x": x0, "y": y0 + 1},
         "l1": {"type": "line", "a": "p1", "b": "p2"}, "l2": {"type": "line", "a": "p2", "b": "p3"}, "l3": {"type": "line", "a": "p3", "b": "p4"},
         "l4": {"type": "line", "a": "p4", "b": "p1"}}
    C = [{"id": "c1", "type": "horizontal", "a": "l1"}, {"id": "c2", "type": "horizontal", "a": "l3"}, {"id": "c3", "type": "vertical", "a": "l2"},
         {"id": "c4", "type": "vertical", "a": "l4"},
         {"id": "c5", "type": "hdistance", "a": "O", "b": "p1", "value": str(x0), "sign": 1}, {"id": "c6", "type": "vdistance", "a": "O", "b": "p1", "value": str(y0), "sign": 1},
         {"id": "c7", "type": "length", "a": "l1", "value": w}, {"id": "c8", "type": "length", "a": "l2", "value": h}]
    return E, C


def main():
    post("/api/file", {"action": "new", "name": "Demo bracket", "save": "--save" in sys.argv})
    op("set_variable", name="w", expr="60 mm")
    op("set_variable", name="t", expr="6 mm")
    E, C = rect("#w", "40 mm", -30, -20)
    sk = op("add_feature", type="sketch", params={"plane": [{"t": "plane", "id": "top"}], "entities": E, "constraints": C})["id"]
    ex = op("add_feature", type="extrude", params={"profile": [{"t": "sketch", "id": sk}], "depth": "#t", "op": "new"})["id"]
    E2, C2 = rect("#t", "40 mm", -30, -20)
    sk2 = op("add_feature", type="sketch", params={"plane": [{"t": "plane", "id": "top"}], "entities": E2, "constraints": C2})["id"]
    op("add_feature", type="extrude", params={"profile": [{"t": "sketch", "id": sk2}], "depth": "36 mm", "op": "add"})
    op("add_feature", type="fillet", params={"edges": [{"t": "q", "kind": "edge", "parallel": "y", "convexity": "concave"}], "radius": "5 mm"})
    op("add_feature", type="fillet", params={"edges": [{"t": "q", "kind": "edge", "parallel": "z", "at": "max x"}], "radius": "8 mm"})
    top = post("/api/query", {"q": {"t": "q", "kind": "face", "normal": "+z", "at": "min z", "created_by": ex}})["results"]
    pts = {"a": {"type": "point", "x": 12, "y": -10}, "b": {"type": "point", "x": 12, "y": 10}}
    sk3 = op("add_feature", type="sketch", params={"plane": [top[0]["ref"]], "entities": pts, "constraints": []})["id"]
    op("add_feature", type="hole", params={"at": [{"t": "skpoint", "sketch": sk3, "id": "a"}, {"t": "skpoint", "sketch": sk3, "id": "b"}],
                                           "size": "M5", "kind": "counterbore"})
    # two tapped holes in the upright wall, from its outer face
    wall = post("/api/query", {"q": {"t": "q", "kind": "face", "normal": "-x"}})["results"]
    sk4 = op("add_feature", type="sketch", params={"plane": [wall[0]["ref"]], "entities": {"n1": {"type": "point", "x": -10, "y": 24},
                                                                                           "n2": {"type": "point", "x": 10, "y": 24}}, "constraints": []})["id"]
    last = op("add_feature", type="hole", params={"at": [{"t": "skpoint", "sketch": sk4, "id": "n1"}, {"t": "skpoint", "sketch": sk4, "id": "n2"}],
                                                  "size": "M3", "fit": "tap", "end": "blind", "depth": "8 mm"})
    st = last["state"]
    for f in st["doc"]["features"]:
        r = st["results"][f["id"]]
        print(f"{f['id']:4s} {f['type']:12s} {r['status']:6s} {r['ms']:7.1f} ms  {r['message']}")
    print("parts", [(b["id"], b["name"]) for b in st["bodies"]], "| rebuild", st["regen_ms"], "ms")
    if "--study" in sys.argv:
        import time
        op("set_body", id=ex, name="Bracket", material="PETG")
        sid = op("add_study", study={
            "type": "static", "name": "50 N on the bolts", "mesh": {"quality": "standard"},
            "fixtures": [{"type": "fixed", "faces": [{"t": "q", "kind": "face", "normal": "-x"}]}],
            "loads": [{"type": "force", "faces": [{"t": "q", "kind": "face", "type": "cylinder", "role": "hole"}], "magnitude": "50", "direction": "-z"}]})["id"]
        post("/api/study/run", {"id": sid})
        while True:
            s = json.load(urllib.request.urlopen(f"{URL}/api/study/{sid}/status"))
            if s["state"] in ("done", "error", "cancelled"):
                break
            time.sleep(0.5)
        if s["state"] == "done":
            sm = s["summary"]
            print(f"stress study: max {sm['max_von_mises']:.2f} MPa, deflection {sm['max_disp']:.3f} mm, factor of safety {sm['min_fos']:.2f}, {sm['seconds']} s")
        else:
            print("stress study failed:", s.get("error"))


if __name__ == "__main__":
    main()
