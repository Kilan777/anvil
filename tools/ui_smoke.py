"""End-to-end check of the UI with real mouse and keyboard input (headless Chrome).

    .venv/bin/python tools/ui_smoke.py [http://127.0.0.1:8150] [--shots DIR]

Draws a dimensioned sketch, extrudes it, fillets, runs a draft stress study, and checks the numbers.
Uses a scratch document (nothing is saved to the user's document folder).
"""
import json
import math
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tools.browser import Browser  # noqa: E402

URL = next((a for a in sys.argv[1:] if a.startswith("http")), "http://127.0.0.1:8150")
SHOTS = sys.argv[sys.argv.index("--shots") + 1] if "--shots" in sys.argv else None
OX, OY = 264, 78          # canvas offset on the page (re-read from the page once it has loaded)
TOP = {"origin": [0, 0, 0], "x": [1, 0, 0], "normal": [0, 0, 1]}


def main():
    import urllib.request
    req = urllib.request.Request(URL + "/api/file", json.dumps({"action": "new", "name": "UI smoke", "save": False}).encode(), {"Content-Type": "application/json"})
    urllib.request.urlopen(req)
    b = Browser()
    ok = True

    def check(name, cond, detail=""):
        nonlocal ok
        print(("  ok   " if cond else "  FAIL ") + name + (f"   {detail}" if detail else ""))
        ok = ok and bool(cond)

    def shot(name):
        if SHOTS:
            os.makedirs(SHOTS, exist_ok=True)
            b.shot(os.path.join(SHOTS, name + ".png"))

    def P(u, v):
        x, y = json.loads(b.js(f"JSON.stringify(app.viewport.planeToScreen({json.dumps(TOP)}, {u}, {v}))"))
        return x + OX, y + OY

    def idle():
        b.js("(app.sketcher.idle ? app.sketcher.idle() : Promise.resolve()).then(()=>app.liveIdle()).then(()=>1)")
        settle()

    def settle():
        """Wait until the camera has stopped moving (view animations)."""
        last = None
        for _ in range(60):
            cur = b.js("JSON.stringify([app.viewport.zoom, app.viewport.yaw, app.viewport.pitch, app.viewport.target.toArray(), !!app.viewport.anim])")
            if cur == last and cur.endswith("false]"):
                return
            last = cur
            time.sleep(0.15)

    def typed(text):
        b.type(text)
        b.key("Enter")
        time.sleep(0.5)
        idle()

    try:
        b.goto(URL + "/")
        b.wait("!!(window.app && app.state)", 90)
        time.sleep(0.8)
        global OX, OY
        OX, OY = json.loads(b.js("JSON.stringify((r => [r.left, r.top])(document.getElementById('gl').getBoundingClientRect()))"))
        # ---- sketch on the Top plane
        b.key("S", modifiers=8)
        time.sleep(0.5)
        r = json.loads(b.js("JSON.stringify((()=>{const r=document.querySelector('.row[data-plane=top]').getBoundingClientRect(); return [r.left+40, r.top+12]})())"))
        b.click(*r)
        b.wait("app.sketcher.active === true", 20)
        time.sleep(1.0)
        idle()
        # rectangle (two clicks), then dimension two sides
        b.key("g")
        time.sleep(0.2)
        b.click(*P(-22, -13)); time.sleep(0.2)
        b.move(*P(0, 0)); time.sleep(0.1)
        b.click(*P(25, 17)); time.sleep(0.6)
        idle()
        b.key("Escape"); time.sleep(0.2)
        n_lines = b.js("Object.values(app.sketcher.E).filter(e=>e.type==='line').length")
        check("rectangle drawn", n_lines == 4, f"{n_lines} lines")
        b.key("d"); time.sleep(0.2)
        b.click(*P(1.5, -13)); time.sleep(0.3)          # bottom line
        b.click(*P(1.5, -19)); time.sleep(0.5)          # place below
        typed("60")
        b.key("d"); time.sleep(0.2)
        b.click(*P(b.js("Math.max(...Object.values(app.sketcher.E).filter(e=>e.type==='point').map(p=>p.x))"), 1.0)); time.sleep(0.3)   # right line
        x_right = b.js("Math.max(...Object.values(app.sketcher.E).filter(e=>e.type==='point').map(p=>p.x))")
        b.click(*P(x_right + 7, 1.0)); time.sleep(0.5)
        typed("40")
        b.key("Escape"); time.sleep(0.2)
        xs = json.loads(b.js("JSON.stringify(Object.values(app.sketcher.E).filter(e=>e.type==='point').map(p=>[p.x,p.y]))"))
        w = max(p[0] for p in xs) - min(p[0] for p in xs)
        h = max(p[1] for p in xs) - min(p[1] for p in xs)
        check("dimensions drive the rectangle", abs(w - 60) < 1e-6 and abs(h - 40) < 1e-6, f"{w:.3f} x {h:.3f}")
        # circle in the middle, diameter 12
        xm = (max(p[0] for p in xs) + min(p[0] for p in xs)) / 2
        ym = (max(p[1] for p in xs) + min(p[1] for p in xs)) / 2
        b.key("c"); time.sleep(0.2)
        b.click(*P(xm + 3, ym + 2)); time.sleep(0.2)
        b.move(*P(xm + 6, ym + 4)); time.sleep(0.1)
        b.click(*P(xm + 8, ym + 5)); time.sleep(0.6)
        idle()
        b.key("Escape"); time.sleep(0.2)
        b.key("d"); time.sleep(0.2)
        cx, cy, cr = json.loads(b.js("JSON.stringify((()=>{const E=app.sketcher.E; const c=Object.values(E).find(e=>e.type==='circle'); return [E[c.c].x, E[c.c].y, c.r]})())"))
        b.click(*P(cx + cr, cy)); time.sleep(0.3)
        b.click(*P(cx + cr + 6, cy + 6)); time.sleep(0.5)
        typed("12")
        b.key("Escape"); time.sleep(0.3)
        r_now = b.js("Object.values(app.sketcher.E).find(e=>e.type==='circle').r")
        check("circle diameter set", abs(r_now - 6) < 1e-6, f"r = {r_now}")
        # drag a corner: the rectangle keeps its size (dimensions hold)
        corner = min(xs, key=lambda p: p[0] + p[1])
        corner = json.loads(b.js("JSON.stringify((()=>{const ps=Object.values(app.sketcher.E).filter(e=>e.type==='point'); const p=ps.reduce((a,b)=>a.x+a.y<b.x+b.y?a:b); return [p.x,p.y]})())"))
        b.drag(*P(*corner), *P(corner[0] - 8, corner[1] - 5), steps=6); time.sleep(0.8)
        idle()
        xs2 = json.loads(b.js("JSON.stringify(Object.values(app.sketcher.E).filter(e=>e.type==='line').flatMap(l=>[app.sketcher.E[l.a], app.sketcher.E[l.b]]).map(p=>[p.x,p.y]))"))
        w2 = max(p[0] for p in xs2) - min(p[0] for p in xs2)
        moved = abs(min(p[0] for p in xs2) - corner[0]) > 2
        check("dragging keeps the dimensions", abs(w2 - 60) < 1e-6 and moved, f"width {w2:.3f}, moved {moved}")
        b.key("z", modifiers=2); time.sleep(0.6); idle()      # undo the drag
        shot("1_sketch")
        fid = b.js("app.sketcher.fid")
        # finish
        b.js("document.querySelector('#dialog-host .dlg .ok').click()")
        b.wait("app.sketcher.active === false", 20)
        time.sleep(0.8)
        regions = b.js(f"app.state.sketches['{fid}'].regions.length")
        check("sketch finished with regions", regions == 2, f"{regions} regions, dof {b.js(f'app.state.sketches[{json.dumps(fid)}].dof')}")
        # ---- extrude: click the outer region, Shift+E, depth 8
        b.js("app.viewport.setView('iso', false); app.viewport.fit(false); 1"); time.sleep(0.6)
        pt = json.loads(b.js(f"JSON.stringify(app.viewport.worldToScreen([{corner[0] + 5}, {corner[1] + 5}, 0]))"))
        b.click(pt[0] + OX, pt[1] + OY); time.sleep(0.4)
        check("region selected", b.js("app.sel[0]?.ref.t") == "region", str(b.js("JSON.stringify(app.sel.map(s=>s.ref.t))")))
        b.key("E", modifiers=8)
        b.wait("!!app.dialog.fid", 20); time.sleep(0.5)
        b.js("(()=>{const i=[...document.querySelectorAll('.dlg .fld')].find(f=>f.querySelector('label')?.textContent==='Depth').querySelector('input'); i.focus(); i.select(); return 1})()")
        b.type("8"); time.sleep(0.6)
        b.key("Enter")
        b.wait("!app.dialog.fid && app.state.bodies.length === 1", 20)
        bid = b.js("app.state.bodies[0].id")
        vol = b.js(f"fetch('/api/massprops/{bid}').then(r=>r.json()).then(j=>j.volume_mm3)")
        want = (60 * 40 - math.pi * 36) * 8
        check("extrude volume", abs(vol - want) < 1e-3, f"{vol:.3f} vs {want:.3f}")
        shot("2_extrude")
        # ---- fillet the four vertical corners: pick one edge, then add the rest by query through the dialog API
        b.js("app.startFeature('fillet', {edges:[{t:'q', kind:'edge', parallel:'z', type:'line', length:[7.9, 8.1], convexity:'convex'}], radius:'4 mm'}).then(()=>1)")
        b.wait("!!app.dialog.fid", 20); time.sleep(0.8)
        b.key("Enter")
        b.wait("!app.dialog.fid", 20); time.sleep(0.5)
        vol2 = b.js(f"fetch('/api/massprops/{bid}').then(r=>r.json()).then(j=>j.volume_mm3)")
        check("fillet volume", abs(vol2 - (want - (4 - math.pi) * 16 * 8)) < 1e-3, f"{vol2:.3f}")
        # ---- undo / redo
        b.key("z", modifiers=2); time.sleep(0.8)
        check("undo removes the fillet", b.js("app.state.doc.features.length") == 2)
        b.key("z", modifiers=10); time.sleep(0.8)
        check("redo brings it back", b.js("app.state.doc.features.length") == 3)
        # ---- edit the sketch dimension through the sketch (double-click feature), model follows
        b.js(f"app.editFeature('{fid}').then(()=>1)")
        b.wait("app.sketcher.active === true", 20); time.sleep(1.5); idle()
        ok_dim = b.js("(()=>{const c=app.sketcher.C.find(c=>String(c.value)==='60'); if(!c) return false; c.value='#len'; return true})()")
        b.js("app.op('set_variable', {name:'len', expr:'80 mm'}).then(()=>1)"); time.sleep(0.5)
        b.js("(app.sketcher.apply ? app.sketcher.apply(()=>{}) : Promise.resolve()).then(()=>1).catch(()=>1)"); time.sleep(0.6); idle()
        b.js("document.querySelector('#dialog-host .dlg .ok').click()")
        b.wait("app.sketcher.active === false", 20); time.sleep(1.0)
        vol3 = b.js(f"fetch('/api/massprops/{bid}').then(r=>r.json()).then(j=>j.volume_mm3)")
        want3 = (80 * 40 - math.pi * 36) * 8 - (4 - math.pi) * 16 * 8
        check("sketch dimension tied to a variable drives the solid", ok_dim and abs(vol3 - want3) < 1e-3, f"{vol3:.3f} vs {want3:.3f}")
        errs = b.js("JSON.stringify(Object.entries(app.state.results).filter(([k,v])=>v.status==='error').map(([k,v])=>v.message))")
        check("no feature errors", errs == "[]", errs)
        shot("3_final")
        # ---- simulate: PETG, fix one end, push on the other, draft mesh
        b.js(f"app.op('set_body', {{id:'{bid}', material:'PETG'}}).then(()=>1)"); time.sleep(0.4)
        b.js("""app.op('add_study', {study:{type:'static', name:'Smoke', mesh:{quality:'draft'},
              fixtures:[{type:'fixed', faces:[{t:'q', kind:'face', normal:'-x'}]}],
              loads:[{type:'force', faces:[{t:'q', kind:'face', normal:'+x'}], magnitude:'20', direction:'-z'}]}}).then(()=>1)""")
        time.sleep(0.4)
        b.js("app.setMode('sim'); 1"); time.sleep(1.5)
        b.js("app.sim.run(); 1")
        b.wait("app.sim.status[app.sim.sel]?.state === 'done' || app.sim.status[app.sim.sel]?.state === 'error'", 400)
        st = json.loads(b.js("JSON.stringify(app.sim.status[app.sim.sel])"))
        check("stress study solved", st["state"] == "done", st.get("error", ""))
        if st["state"] == "done":
            sm = st["summary"]
            check("reaction balances the load", abs(sm["reactions"][0][2] - 20) < 1e-3, str(sm["reactions"][0]))
            b.wait("!!app.sim.plot", 30); time.sleep(1.0)
            shot("4_stress")
        logs = [l for l in b.logs if l.startswith("EXCEPTION") or l.startswith("error")]
        check("no JavaScript errors", not logs, " | ".join(logs[:3]))
    finally:
        b.close()
    print("PASS" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
