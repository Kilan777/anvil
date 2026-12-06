"""Regenerate the FEMM material table embedded in anvil/fea/magmaterials.py.

Usage:  .venv/bin/python tests/femm_ref/gen_matlib_data.py [path/to/matlib.dat]
Prints the `_FEMM_DATA = {...}` literal; paste it between the BEGIN/END markers in
magmaterials.py.  Anvil does not need FEMM at run time: the data is embedded.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from anvil.fea.magmaterials import parse_femm_matlib  # noqa: E402

KEEP = [
    # permanent magnets
    "NdFeB 52 MGOe", "NdFeB 37 MGOe", "NdFeB 32 MGOe",
    "N30", "N33", "N35", "N38", "N40", "N42", "N45", "N48", "N50", "N52", "N55",
    "N30EH@20C", "N30EH@100C", "N30EH@180C",
    "SmCo 27 MGOe", "SmCo 24 MGOe", "SmCo 20 MGOe",
    "SmCo18(1:5)", "SmCo20(1:5)", "SmCo22(1:5)", "SmCo24(1:5)",
    "SmCo24", "SmCo26", "SmCo28", "SmCo30", "SmCo32",
    "Ceramic 1", "Ceramic 5", "Ceramic 8", "Y25", "Y30",
    "Alnico 5", "Alnico 8", "NdFeB 10 MGOe (Bonded)",
    # soft iron / steels
    "Pure Iron", "1006 Steel", "1010 Steel", "1018 Steel", "1020 Steel", "1117 Steel",
    "416 Stainless Steel", "430 Stainless Steel", "455 Stainless Steel",
    "M-15 Steel", "M-19 Steel", "M-22 Steel", "M-27 Steel", "M-36 Steel", "M-43 Steel", "M-45 Steel",
    "Hiperco-50", "Vanadium Permedur", "Mu Metal",
    'Carpenter Silicon Core Iron "A", 1066C Anneal',
    "Hot rolled low-carbon steel", "Cold rolled low carbon strip steel",
    "Gray iron, as cast", "Nodular cast iron", "Steel castings, as cast",
    # non-magnetic
    "Air", "304 Stainless Steel", "316 Stainless Steel", "Copper", "Aluminum, 6061-T6",
    "Aluminum, 1100", "Titanium",
]


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else os.path.expanduser("~/.wine/drive_c/femm42/bin/matlib.dat")
    lib = parse_femm_matlib(path)
    print("_FEMM_DATA = {")
    for name in KEEP:
        m = lib[name]
        bh = ", ".join(f"({b!r}, {h!r})" for b, h in m["bh"])
        print(f"    {name!r}: {{'mu_r': {m['mu_r']!r}, 'Hc': {m['Hc']!r}, 'lam_fill': {m['lam_fill']!r}, "
              f"'bh': [{bh}]}},")
    print("}")


if __name__ == "__main__":
    main()
