"""Feature definitions: Anvil's answer to FeatureScript, in Python.

A feature is a function ``fn(ctx, p)`` registered with a parameter spec.  The spec drives the
dialog the UI builds, the validation, and what Claude sees through the MCP tools.  The same
API is used by the built-in features and by custom ones dropped into ``~/.anvil/features/``
(or a ``features/`` folder next to a document).

    from anvil.feature import feature, P

    @feature("my_boss", "Boss", category="Custom", params=[
        P.ref("at", "Points", kinds=["skpoint", "vertex"]),
        P.length("dia", "Diameter", "8 mm"),
        P.length("height", "Height", "5 mm"),
    ])
    def my_boss(ctx, p):
        for pt in p.at:
            tool = ctx.k.cylinder_tool(ctx.axis_at(pt), p.dia / 2, p.height, ctx.fid)
            ctx.apply(tool, "add")
"""
from __future__ import annotations

import importlib.util
import os
import sys
import traceback
from dataclasses import dataclass, field
from types import SimpleNamespace

REGISTRY: dict[str, "FeatureDef"] = {}
LOAD_ERRORS: dict[str, str] = {}


class FeatureError(Exception):
    """Raised by a feature to report a problem to the user (shown on the feature in the tree)."""

    def __init__(self, msg, param=None):
        super().__init__(msg)
        self.param = param


@dataclass
class FeatureDef:
    type: str
    name: str
    fn: object
    params: list
    category: str = "Custom"
    icon: str = ""
    description: str = ""
    source: str = ""
    edit_logic: object = None      # fn(old_params, new_params, changed_key) -> new_params (like FS editing logic)
    toolbar: object = None         # {"after": feature type, "label": str, "key": "Shift+N"}: a place in the tool row

    def flat_params(self):
        out = []

        def walk(ps):
            for p in ps:
                if p["kind"] == "group":
                    walk(p["params"])
                else:
                    out.append(p)
        walk(self.params)
        return out

    def defaults(self):
        return {p["id"]: p.get("default") for p in self.flat_params() if p["kind"] not in ("label",)}

    def to_json(self):
        return {"type": self.type, "name": self.name, "category": self.category, "icon": self.icon,
                "description": self.description, "params": self.params, "source": self.source, "toolbar": self.toolbar}


def feature(type: str, name: str, params: list, category="Custom", icon="", description="", edit_logic=None, toolbar=None):
    def deco(fn):
        src = ""
        try:
            src = os.path.abspath(sys.modules[fn.__module__].__file__)
        except Exception:  # noqa: BLE001
            pass
        REGISTRY[type] = FeatureDef(type=type, name=name, fn=fn, params=params, category=category, icon=icon,
                                    description=description or (fn.__doc__ or "").strip(), source=src, edit_logic=edit_logic,
                                    toolbar=toolbar)
        return fn
    return deco


class P:
    """Parameter spec builders."""

    @staticmethod
    def _base(kind, id, label, default, **kw):
        d = {"kind": kind, "id": id, "label": label, "default": default}
        d.update({k: v for k, v in kw.items() if v is not None})
        return d

    @staticmethod
    def length(id, label, default="10 mm", min=None, max=None, show_if=None, help=None):
        return P._base("length", id, label, default, min=min, max=max, show_if=show_if, help=help)

    @staticmethod
    def angle(id, label, default="0 deg", min=None, max=None, show_if=None, help=None):
        return P._base("angle", id, label, default, min=min, max=max, show_if=show_if, help=help)

    @staticmethod
    def number(id, label, default=1.0, min=None, max=None, show_if=None, help=None):
        return P._base("number", id, label, default, min=min, max=max, show_if=show_if, help=help)

    @staticmethod
    def integer(id, label, default=1, min=None, max=None, show_if=None, help=None):
        return P._base("integer", id, label, default, min=min, max=max, show_if=show_if, help=help)

    @staticmethod
    def boolean(id, label, default=False, show_if=None, help=None):
        return P._base("boolean", id, label, default, show_if=show_if, help=help)

    @staticmethod
    def enum(id, label, options, default=None, show_if=None, help=None, style=None):
        """options: list of values or (value, label) pairs. style: 'tabs' for a horizontal selector."""
        opts = [{"value": o, "label": str(o)} if not isinstance(o, (tuple, list)) else {"value": o[0], "label": o[1]} for o in options]
        return P._base("enum", id, label, default if default is not None else opts[0]["value"], options=opts, show_if=show_if,
                       help=help, style=style)

    @staticmethod
    def string(id, label, default="", show_if=None, help=None, multiline=None, language=None):
        return P._base("string", id, label, default, show_if=show_if, help=help, multiline=multiline, language=language)

    @staticmethod
    def ref(id, label, kinds, max=None, optional=False, show_if=None, help=None):
        """A selection.  kinds: any of face, edge, vertex, body, region, sketch, plane, skpoint, skedge, axis.
        Always evaluates to a list of resolved references (see anvil.engine)."""
        return P._base("ref", id, label, [], kinds=list(kinds), max=max, optional=optional or None, show_if=show_if, help=help)

    @staticmethod
    def group(label, params, collapsed=False, show_if=None):
        return {"kind": "group", "label": label, "params": params, "collapsed": collapsed, **({"show_if": show_if} if show_if else {})}

    @staticmethod
    def lookup(id, label, table: dict, levels: list, default: dict, show_if=None, help=None):
        """Cascading lookup (standard -> size -> type ...), like an Onshape lookup table.
        table: nested dicts, leaves are {param_id: expr} maps applied to the feature's params."""
        return P._base("lookup", id, label, default, table=table, levels=levels, show_if=show_if, help=help)

    @staticmethod
    def op(id="op", default="new", show_if=None):
        return P.enum(id, "Result", [("new", "New"), ("add", "Add"), ("remove", "Remove"), ("intersect", "Intersect")],
                      default, style="tabs", show_if=show_if)

    @staticmethod
    def scope(id="scope", show_if=None):
        return P.ref(id, "Merge scope (blank = all parts)", kinds=["body"], optional=True, show_if=show_if)


def visible(spec: dict, params: dict) -> bool:
    """Evaluate a param's show_if against the current parameter values."""
    cond = spec.get("show_if")
    return _cond(cond, params)


def _cond(cond, params):
    if not cond:
        return True
    if isinstance(cond, list):          # OR of conditions
        return any(_cond(c, params) for c in cond)
    for k, want in cond.items():
        if k == "not":
            if _cond(want, params):
                return False
            continue
        have = params.get(k)
        if isinstance(have, dict) and "shape" in have and not isinstance(want, dict):
            have = have.get("shape")
        if isinstance(want, (list, tuple)):
            if have not in want:
                return False
        elif have != want:
            return False
    return True


# --------------------------------------------------------------------------- loading
def load_builtin():
    from . import features  # noqa: F401  (imports register everything)
    features.load_all()
    import importlib
    importlib.import_module("anvil.features.derive")


def load_dir(path: str):
    """Load every .py in a directory as custom features (hot-reloadable)."""
    if not os.path.isdir(path):
        return
    for fn in sorted(os.listdir(path)):
        if fn.endswith(".py") and not fn.startswith("_"):
            load_file(os.path.join(path, fn))


def load_file(path: str):
    name = "anvil_custom_" + os.path.splitext(os.path.basename(path))[0]
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        LOAD_ERRORS.pop(path, None)
    except Exception:  # noqa: BLE001
        LOAD_ERRORS[path] = traceback.format_exc(limit=6)
