"""Topology indexing shared by the CAD core and the FEA modules.

Convention (used everywhere in Anvil):
  * Units are millimetres for length.
  * The faces / edges / vertices of a body are numbered 0..n-1 in the order of
    OCP's TopExp.MapShapes_s(shape, TopAbs_FACE|EDGE|VERTEX, map) (map is 1-based;
    Anvil index = map index - 1; OCP 8: maps live in OCP.collections).  `faces(shape)[i]` is face i.
  * A face reference across several bodies is (body_index, face_index).
"""
from OCP.TopExp import TopExp
from OCP.TopAbs import TopAbs_FACE, TopAbs_EDGE, TopAbs_VERTEX, TopAbs_SOLID
from OCP.collections import IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher as _IMap
from OCP.TopoDS import TopoDS


def _map(shape, kind):
    m = _IMap()
    TopExp.MapShapes_s(shape, kind, m)
    return m


def faces(shape):
    m = _map(shape, TopAbs_FACE)
    return [TopoDS.Face(m.FindKey(i)) for i in range(1, m.Extent() + 1)]


def edges(shape):
    m = _map(shape, TopAbs_EDGE)
    return [TopoDS.Edge(m.FindKey(i)) for i in range(1, m.Extent() + 1)]


def vertices(shape):
    m = _map(shape, TopAbs_VERTEX)
    return [TopoDS.Vertex(m.FindKey(i)) for i in range(1, m.Extent() + 1)]


def solids(shape):
    m = _map(shape, TopAbs_SOLID)
    return [TopoDS.Solid(m.FindKey(i)) for i in range(1, m.Extent() + 1)]


def face_index_map(shape):
    """IndexedMap for fast face -> index lookups: idx = m.FindIndex(face) - 1."""
    return _map(shape, TopAbs_FACE)


def edge_index_map(shape):
    return _map(shape, TopAbs_EDGE)


def read_brep(path_or_text):
    """Load a TopoDS_Shape from a .brep file path or BREP text."""
    from OCP.BRepTools import BRepTools
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Shape
    import os, tempfile
    shape = TopoDS_Shape()
    builder = BRep_Builder()
    if isinstance(path_or_text, str) and os.path.exists(path_or_text):
        BRepTools.Read_s(shape, path_or_text, builder)
    else:
        with tempfile.NamedTemporaryFile("w", suffix=".brep", delete=False) as f:
            f.write(path_or_text)
            p = f.name
        BRepTools.Read_s(shape, p, builder)
        os.unlink(p)
    return shape


def write_brep(shape, path=None):
    """Write a shape to a .brep path, or return BREP text if path is None."""
    from OCP.BRepTools import BRepTools
    import os, tempfile
    if path:
        BRepTools.Write_s(shape, path)
        return path
    with tempfile.NamedTemporaryFile("w", suffix=".brep", delete=False) as f:
        p = f.name
    BRepTools.Write_s(shape, p)
    text = open(p, encoding="utf-8").read()
    os.unlink(p)
    return text
