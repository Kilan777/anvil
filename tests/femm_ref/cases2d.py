"""2D geometries identical to the FEMM reference scripts in this folder (lib.lua).

Each builder returns (regions, problem, depth, force_groups) for
anvil.fea.magnetic2d.solve_magnetostatic_2d.  Group 0 is always the steel (what FEMM's
mo_blockintegral(19) measured), group 1 the magnets.
"""

MAG_W, MAG_T = 25.4, 12.7


def rect(x0, y0, x1, y1):
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def magnet(grade, direction):
    if grade == "LinMag":
        return {"kind": "magnet", "Br": 1.478, "mu_r": 1.05, "direction": direction}
    return {"kind": "magnet", "grade": grade, "direction": direction}


def steel(name):
    if name == "LinSteel":
        return {"kind": "linear", "mu_r": 1000.0}
    return {"kind": "iron", "bh": name}


def single_plate(gap=2.0, tp=10.0, mag="NdFeB 52 MGOe", plate="1018 Steel"):
    """One 25.4 x 12.7 magnet (magnetised +y) over a 200 mm wide plate, depth 50.8 (lib.lua single_plate)."""
    regs = [{"outer": rect(-100, -tp, 100, 0.0), "material": steel(plate)},
            {"outer": rect(-12.7, gap, 12.7, gap + 12.7), "material": magnet(mag, [0, 1])}]
    return regs, "planar", 50.8, [[0], [1]]


def axi_disk(rm=12.7, hm=12.7, gap=1.0, rd=50.0, td=6.0, mag="NdFeB 52 MGOe", disk="1018 Steel"):
    """Axisymmetric: cylinder magnet (radius rm, height hm, +z) above a disk (lib.lua axi_disk)."""
    regs = [{"outer": rect(0, -td, rd, 0.0), "material": steel(disk)},
            {"outer": rect(0, gap, rm, gap + hm), "material": magnet(mag, [0, 1])}]
    return regs, "axisymmetric", 1.0, [[0], [1]]
