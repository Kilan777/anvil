"""Helpers the sketch editor reaches through its solve channel (`drag: {"call": <name>, ...}`, see solver.solve),
so that it needs no server route of its own.

    import_dxf   {"text": <DXF file as text>}  -> the sketch entities of the drawing (anvil.sketch.dxf.import_text)
    fonts        {}                             -> {"fonts": [names a sketch text can use]}
"""
from __future__ import annotations


def call(req: dict, entities: dict, constraints: list, variables: dict | None = None) -> dict:
    name = req.get("call")
    if name == "import_dxf":
        from . import dxf
        return {"ok": True, **dxf.import_text(str(req.get("text", "")))}
    if name == "fonts":
        from . import geometry
        return {"ok": True, "fonts": geometry.fonts()}
    raise ValueError(f"unknown sketch service '{name}'")
