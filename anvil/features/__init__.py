"""Built-in features. Each module registers its features with anvil.feature.feature()."""
import importlib

MODULES = ["sketch", "solids", "modify", "pattern", "construct", "hole", "misc", "thread", "rib", "wrap", "sheetmetal",
           "surface", "curves"]


def load_all():
    for m in MODULES:
        importlib.import_module(f"{__name__}.{m}")
    # any other feature module dropped into this folder is loaded too (local additions that are not part of the
    # repository), after the listed ones
    import os
    here = os.path.dirname(os.path.abspath(__file__))
    for fn in sorted(os.listdir(here)):
        if fn.endswith(".py") and not fn.startswith("_") and fn[:-3] not in MODULES:
            importlib.import_module(f"{__name__}.{fn[:-3]}")
