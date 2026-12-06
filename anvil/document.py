"""The Anvil document: a JSON feature list + variables + studies, with undo, autosave and versions.

Everything the UI and Claude do goes through Document methods, so both stay in sync and every
change is one undo step.
"""
from __future__ import annotations

import copy
import json
import os
import time

from .feature import REGISTRY, visible

DOCS_DIR = os.path.expanduser(os.environ.get("ANVIL_DOCS", "~/Documents/Anvil"))


# What belongs to one Part Studio.  A document holds several tabs (Part Studios and Assemblies); the Part Studio that
# is loaded keeps these keys at the top level of the document (so everything that works on "the model" is unchanged),
# every other Part Studio keeps them in its tab's "content".  data["studio"] names the loaded Part Studio,
# data["active"] the tab that is showing (a Part Studio or an Assembly).
STUDIO_KEYS = ("variables", "features", "rollback", "bodies", "studies", "next_id", "views", "sketch_vis", "plane_vis", "configs")
UNITS = ("mm", "cm", "m", "in", "ft")
TAB_KINDS = {"partstudio": ("ps", "Part Studio"), "assembly": ("asm", "Assembly"), "drawing": ("dwg", "Drawing")}


def new_studio() -> dict:
    return {"variables": [], "features": [], "rollback": None, "bodies": {}, "studies": [], "next_id": 1, "views": {}}


def new_doc(name="Untitled") -> dict:
    return {"anvil": 1, "name": name, "units": "mm", **new_studio(),
            "tabs": [{"id": "ps1", "type": "partstudio", "name": "Part Studio 1"}], "active": "ps1", "studio": "ps1"}


class DocError(Exception):
    pass


class Document:
    def __init__(self, data: dict | None = None, path: str | None = None):
        self.data = data or new_doc()
        self.path = path
        self.undo_stack: list[str] = []
        self.redo_stack: list[str] = []
        self.rev = 0
        self.dirty = False
        self._ensure_tabs()

    # ---------------------------------------------------------------- persistence
    @staticmethod
    def load(path: str) -> "Document":
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        d = Document(data, path)
        return d

    def save(self, path: str | None = None):
        path = path or self.path
        if not path:
            os.makedirs(DOCS_DIR, exist_ok=True)
            base = "".join(c if c.isalnum() or c in " -_" else "_" for c in self.data.get("name", "Untitled")).strip() or "Untitled"
            path = os.path.join(DOCS_DIR, base + ".anvil")
            n = 2
            while os.path.exists(path):
                path = os.path.join(DOCS_DIR, f"{base} {n}.anvil")
                n += 1
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({k: v for k, v in self.data.items() if not k.startswith("_")}, f, indent=1)
        os.replace(tmp, path)
        self.path = path
        self.dirty = False
        return path

    def save_version(self, label: str) -> str:
        if not self.path:
            self.save()
        vdir = self.path + ".versions"
        os.makedirs(vdir, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in label)[:60]
        vp = os.path.join(vdir, f"{stamp}__{safe}.json")
        with open(vp, "w", encoding="utf-8") as f:
            json.dump({k: v for k, v in self.data.items() if not k.startswith("_")}, f)
        return vp

    def versions(self) -> list:
        if not self.path:
            return []
        vdir = self.path + ".versions"
        if not os.path.isdir(vdir):
            return []
        out = []
        for fn in sorted(os.listdir(vdir)):
            if fn.endswith(".json"):
                stamp, _, label = fn[:-5].partition("__")
                out.append({"file": fn, "time": stamp, "label": label})
        return out

    def restore_version(self, file: str):
        with open(os.path.join(self.path + ".versions", os.path.basename(file)), encoding="utf-8") as f:
            data = json.load(f)
        self._checkpoint()
        self._replace(data)
        self._changed()

    # ---------------------------------------------------------------- tabs
    def _ensure_tabs(self):
        d = self.data
        if not d.get("tabs"):
            d["tabs"] = [{"id": "ps1", "type": "partstudio", "name": "Part Studio 1"}]
        studios = [t["id"] for t in d["tabs"] if t["type"] == "partstudio"]
        if d.get("studio") not in studios:
            d["studio"] = next((t for t in studios if "content" not in self.tab(t)), studios[0])
        if d.get("active") not in [t["id"] for t in d["tabs"]]:
            d["active"] = d["studio"]
        for k, v in new_studio().items():
            d.setdefault(k, v)
        d.setdefault("units", "mm")

    def _replace(self, data: dict):
        """Swap in another copy of the document (undo, redo, restore), staying on the tab that is showing."""
        keep = self.data.get("active")
        extra = {k: v for k, v in self.data.items() if k.startswith("_")}
        self.data = data
        self.data.update(extra)
        self._ensure_tabs()
        if keep and any(t["id"] == keep for t in self.data["tabs"]) and keep != self.data["active"]:
            self.activate_tab(keep)

    @property
    def tabs(self) -> list:
        return self.data["tabs"]

    def tab(self, tid: str) -> dict:
        for t in self.data["tabs"]:
            if t["id"] == tid:
                return t
        raise DocError(f"no tab '{tid}'")

    def active_tab(self) -> dict:
        return self.tab(self.data["active"])

    def studio_data(self, tid: str | None = None) -> dict:
        """The content of a Part Studio: the document itself for the loaded one, the tab's stored content otherwise."""
        tid = tid or self.data["studio"]
        if tid == self.data["studio"]:
            return self.data
        t = self.tab(tid)
        if t["type"] != "partstudio":
            raise DocError(f"'{t['name']}' is not a Part Studio")
        return t.setdefault("content", new_studio())

    def activate_tab(self, tid: str):
        t = self.tab(tid)
        d = self.data
        if t["type"] == "partstudio" and tid != d["studio"]:
            cur = self.tab(d["studio"])
            cur["content"] = {k: d.pop(k) for k in STUDIO_KEYS if k in d}
            d.update(t.pop("content", None) or new_studio())
            for k, v in new_studio().items():
                d.setdefault(k, v)
            d["studio"] = tid
        d["active"] = tid
        self._changed()

    def add_tab(self, kind: str, name: str | None = None) -> str:
        if kind not in TAB_KINDS:
            raise DocError("a tab is a 'partstudio', an 'assembly' or a 'drawing'")
        self._checkpoint()
        prefix, label = TAB_KINDS[kind]
        ids = {t["id"] for t in self.tabs}
        names = {t["name"] for t in self.tabs}
        n = 1
        while f"{prefix}{n}" in ids or (name is None and f"{label} {n}" in names):
            n += 1
        tab = {"id": f"{prefix}{n}", "type": kind, "name": name or f"{label} {n}"}
        if kind == "partstudio":
            tab["content"] = new_studio()
        elif kind == "assembly":
            tab.update({"instances": [], "mates": [], "next_id": 1})
        else:
            from . import drawing
            tab.update(drawing.new_drawing())
        self.tabs.append(tab)
        self.activate_tab(tab["id"])
        return tab["id"]

    def rename_tab(self, tid: str, name: str):
        name = (name or "").strip()
        if not name:
            raise DocError("a tab needs a name")
        self._checkpoint()
        self.tab(tid)["name"] = name
        self._changed()

    def delete_tab(self, tid: str):
        t = self.tab(tid)
        studios = [x for x in self.tabs if x["type"] == "partstudio"]
        if t["type"] == "partstudio" and len(studios) == 1:
            raise DocError("a document keeps at least one Part Studio")
        self._checkpoint()
        if tid == self.data["studio"]:
            self.activate_tab(next(x["id"] for x in studios if x["id"] != tid))
        self.data["tabs"] = [x for x in self.tabs if x["id"] != tid]
        if self.data["active"] == tid:
            self.data["active"] = self.data["studio"]
        self._changed()

    def duplicate_tab(self, tid: str) -> str:
        t = self.tab(tid)
        self._checkpoint()
        src = copy.deepcopy(t)
        if t["type"] == "partstudio":
            src["content"] = copy.deepcopy({k: self.studio_data(tid)[k] for k in STUDIO_KEYS if k in self.studio_data(tid)})
        prefix = TAB_KINDS[t["type"]][0]
        ids = {x["id"] for x in self.tabs}
        n = 1
        while f"{prefix}{n}" in ids:
            n += 1
        src["id"] = f"{prefix}{n}"
        src["name"] = f"{t['name']} copy"
        self.tabs.insert(self.tabs.index(t) + 1, src)
        self.activate_tab(src["id"])
        return src["id"]

    def move_tab(self, tid: str, index: int):
        t = self.tab(tid)
        self._checkpoint()
        self.tabs.remove(t)
        self.tabs.insert(max(0, min(int(index), len(self.tabs))), t)
        self._changed()

    # ---------------------------------------------------------------- configurations
    # A Part Studio can have named configurations.  "configs" = {"rows": [{"id", "name"}], "cols": [column], "values":
    # {row id: {column key: value}}, "active": row id}.  A column says what varies: {"kind": "variable", "name"},
    # {"kind": "param", "feature", "param"} or {"kind": "suppress", "feature"}; its key is "variable:<name>",
    # "param:<fid>:<param>" or "suppress:<fid>".  The first row ("default") is the document as written; another row
    # overrides only the cells it has a value for.  effective() gives the Part Studio as a configuration sees it.
    @staticmethod
    def col_key(col: dict) -> str:
        if col["kind"] == "variable":
            return f"variable:{col['name']}"
        if col["kind"] == "param":
            return f"param:{col['feature']}:{col['param']}"
        if col["kind"] == "suppress":
            return f"suppress:{col['feature']}"
        raise DocError("a configured item is a variable, a feature parameter or a feature's suppression")

    def configs(self, tid: str | None = None) -> dict:
        c = self.studio_data(tid).setdefault("configs", {})
        c.setdefault("rows", [{"id": "default", "name": "Default"}])
        c.setdefault("cols", [])
        c.setdefault("values", {})
        if c.get("active") not in [r["id"] for r in c["rows"]]:
            c["active"] = c["rows"][0]["id"]
        return c

    def _config_cells(self) -> dict | None:
        """Where edits of configured values go while a configuration other than the first is showing."""
        c = self.data.get("configs")
        if not c or not c.get("cols") or c.get("active") in (None, c["rows"][0]["id"]):
            return None
        return {"keys": {self.col_key(col) for col in c["cols"]}, "values": c["values"].setdefault(c["active"], {})}

    def config_row(self, tid: str | None, ref: str | None) -> str:
        """A configuration's id from its id or name (None = the active one)."""
        c = self.configs(tid)
        if not ref:
            return c["active"]
        for r in c["rows"]:
            if ref in (r["id"], r["name"]):
                return r["id"]
        raise DocError(f"no configuration '{ref}'")

    @staticmethod
    def effective(content: dict, config: str | None = None) -> dict:
        """The Part Studio content as one configuration sees it (a shallow copy with the configured variables,
        parameters and suppression states replaced).  config = row id or name; None = the active one."""
        c = content.get("configs")
        if not c or not c.get("cols") or not c.get("rows"):
            return content
        rid = config or c.get("active")
        row = next((r for r in c["rows"] if rid in (r["id"], r["name"])), None)
        if row is None:
            raise DocError(f"no configuration '{config}'")
        vals = c.get("values", {}).get(row["id"]) or {}
        if row["id"] == c["rows"][0]["id"] or not vals:
            return content
        out = dict(content)
        out["variables"] = [dict(v, expr=str(vals[f"variable:{v['name']}"])) if f"variable:{v['name']}" in vals else v
                            for v in content.get("variables", [])]
        feats = []
        for f in content.get("features", []):
            g = None
            if f"suppress:{f['id']}" in vals:
                g = dict(f)
                if vals[f"suppress:{f['id']}"]:
                    g["suppressed"] = True
                else:
                    g.pop("suppressed", None)
            pre = f"param:{f['id']}:"
            over = {k[len(pre):]: v for k, v in vals.items() if k.startswith(pre)}
            if over:
                g = dict(g or f)
                g["params"] = {**f.get("params", {}), **over}
            feats.append(g or f)
        out["features"] = feats
        return out

    def config_op(self, name: str, a: dict):
        c = self.configs()
        self._checkpoint()
        rows = c["rows"]
        if name == "config_add":
            n = 1
            while f"c{n}" in [r["id"] for r in rows]:
                n += 1
            row = {"id": f"c{n}", "name": (a.get("name") or f"Configuration {len(rows) + 1}").strip()}
            rows.append(row)
            if a.get("copy_of"):
                src = self.config_row(None, a["copy_of"])
                c["values"][row["id"]] = copy.deepcopy(c["values"].get(src, {}))
            c["active"] = row["id"]
            self._changed()
            return row["id"]
        if name == "config_add_col":
            col = {k: a[k] for k in ("kind", "name", "feature", "param") if a.get(k) is not None}
            key = self.col_key(col)
            if col["kind"] == "variable" and not any(v["name"] == col["name"] for v in self.data["variables"]):
                raise DocError(f"no variable '#{col['name']}'")
            if col["kind"] in ("param", "suppress"):
                self.feature(col["feature"])
            if key not in [self.col_key(x) for x in c["cols"]]:
                c["cols"].append(col)
            self._changed()
            return key
        if name == "config_remove_col":
            c["cols"] = [x for x in c["cols"] if self.col_key(x) != a["key"]]
            for vals in c["values"].values():
                vals.pop(a["key"], None)
            self._changed()
            return None
        rid = self.config_row(None, a.get("id"))
        if name == "config_activate":
            c["active"] = rid
        elif name == "config_rename":
            if not (a.get("name") or "").strip():
                raise DocError("a configuration needs a name")
            next(r for r in rows if r["id"] == rid)["name"] = a["name"].strip()
        elif name == "config_delete":
            if rid == rows[0]["id"]:
                raise DocError("the first configuration is the document itself and stays")
            c["rows"] = [r for r in rows if r["id"] != rid]
            c["values"].pop(rid, None)
            if c["active"] == rid:
                c["active"] = c["rows"][0]["id"]
        elif name == "config_set":
            key = a["key"]
            if key not in [self.col_key(x) for x in c["cols"]]:
                raise DocError(f"'{key}' is not a configured item")
            if rid == rows[0]["id"]:                       # the first row is the document itself
                kind, _, rest = key.partition(":")
                if kind == "variable":
                    next(v for v in self.data["variables"] if v["name"] == rest)["expr"] = str(a["value"])
                elif kind == "suppress":
                    f = self.feature(rest)
                    f.pop("suppressed", None)
                    if a["value"]:
                        f["suppressed"] = True
                else:
                    fid, _, par = rest.partition(":")
                    self.feature(fid)["params"][par] = a["value"]
            elif a.get("value") is None:
                c["values"].get(rid, {}).pop(key, None)
            else:
                c["values"].setdefault(rid, {})[key] = a["value"]
        else:
            raise DocError(f"unknown operation '{name}'")
        self._changed()
        return None

    def set_units(self, units: str):
        """Change the unit that bare numbers are read in.  Nothing moves: every existing length that was typed without
        a unit gets the old unit written next to it first."""
        from . import units as U
        import re
        if units not in UNITS:
            raise DocError(f"units must be one of {', '.join(UNITS)}")
        old = self.data.get("units", "mm")
        if units == old:
            return
        self._checkpoint()
        contents = [self.data] + [t["content"] for t in self.tabs if t["type"] == "partstudio" and "content" in t]
        for content in contents:
            vals, _ = U.resolve_variables(content.get("variables", []), old)

            def pin(expr):
                if isinstance(expr, bool) or expr is None:
                    return expr
                if isinstance(expr, (int, float)):
                    return f"{expr:g} {old}"
                try:
                    q = U.evaluate(expr, vals)
                except Exception:  # noqa: BLE001
                    return expr
                if q.d != U.NONE:
                    return expr
                text = str(expr).strip()
                return f"{text} {old}" if re.fullmatch(r"-?\d+(\.\d+)?", text) else f"({text}) {old}"

            for f in content.get("features", []):
                params = f.get("params", {})
                fdef = REGISTRY.get(f["type"])
                if fdef:
                    for spec in fdef.flat_params():
                        if spec["kind"] == "length" and params.get(spec["id"]) is not None:
                            params[spec["id"]] = pin(params[spec["id"]])
                if f["type"] == "sketch":
                    for c in params.get("constraints", []):
                        if c.get("value") is not None and c.get("type") != "angle":
                            c["value"] = pin(c["value"])
        self.data["units"] = units
        self._changed()

    # ---------------------------------------------------------------- undo
    def _snapshot(self) -> str:
        return json.dumps({k: v for k, v in self.data.items() if not k.startswith("_")})

    def _checkpoint(self):
        self.undo_stack.append(self._snapshot())
        if len(self.undo_stack) > 300:
            self.undo_stack.pop(0)
        self.redo_stack.clear()

    def _changed(self):
        self.rev += 1
        self.dirty = True

    def undo(self) -> bool:
        if not self.undo_stack:
            return False
        self.redo_stack.append(self._snapshot())
        self._replace(json.loads(self.undo_stack.pop()))
        self._changed()
        return True

    def redo(self) -> bool:
        if not self.redo_stack:
            return False
        self.undo_stack.append(self._snapshot())
        self._replace(json.loads(self.redo_stack.pop()))
        self._changed()
        return True

    # ---------------------------------------------------------------- features
    @property
    def features(self) -> list:
        return self.data["features"]

    def feature(self, fid: str) -> dict:
        for f in self.features:
            if f["id"] == fid:
                return f
        raise DocError(f"no feature '{fid}'")

    def index(self, fid: str) -> int:
        for i, f in enumerate(self.features):
            if f["id"] == fid:
                return i
        raise DocError(f"no feature '{fid}'")

    def _auto_name(self, ftype: str) -> str:
        base = REGISTRY[ftype].name if ftype in REGISTRY else ftype
        n = 1
        names = {f.get("name") for f in self.features}
        while f"{base} {n}" in names:
            n += 1
        return f"{base} {n}"

    def add_feature(self, ftype: str, params: dict | None = None, name: str | None = None, index: int | None = None,
                    checkpoint=True) -> str:
        if ftype not in REGISTRY:
            raise DocError(f"unknown feature type '{ftype}'. Known: {', '.join(sorted(REGISTRY))}")
        if checkpoint:
            self._checkpoint()
        fdef = REGISTRY[ftype]
        given = copy.deepcopy(params or {})
        self._check_keys(fdef, given)
        if fdef.edit_logic:
            given = fdef.edit_logic(None, given)
        p = copy.deepcopy(fdef.defaults())
        unit = self.data.get("units", "mm")
        if unit != "mm":                                   # defaults read in the document's unit ("10 mm" -> "0.394 in")
            from .units import convert_default
            for spec in fdef.flat_params():
                if spec["kind"] == "length" and spec["id"] in p:
                    p[spec["id"]] = convert_default(p[spec["id"]], unit)
        p.update(given)
        fid = f"f{self.data['next_id']}"
        self.data["next_id"] += 1
        feat = {"id": fid, "type": ftype, "name": name or self._auto_name(ftype), "params": p}
        rb = self.data.get("rollback")
        if index is None:
            index = rb if rb is not None else len(self.features)
        self.features.insert(index, feat)
        if rb is not None and index <= rb:
            self.data["rollback"] = rb + 1
        self._changed()
        return fid

    def _check_keys(self, fdef, given: dict):
        known = {p["id"] for p in fdef.flat_params()}
        bad = [k for k in given if k not in known]
        if bad:
            raise DocError(f"{fdef.type}: unknown parameter(s) {bad}. Parameters: {sorted(known)}")

    def update_feature(self, fid: str, params: dict | None = None, name: str | None = None, suppressed: bool | None = None,
                       checkpoint=True, replace=False):
        f = self.feature(fid)
        if checkpoint:
            self._checkpoint()
        if params is not None:
            fdef = REGISTRY.get(f["type"])
            if fdef:
                self._check_keys(fdef, params)
            old = copy.deepcopy(f["params"])
            new = copy.deepcopy(params) if replace else {**old, **copy.deepcopy(params)}
            if fdef and fdef.edit_logic:
                new = fdef.edit_logic(old, new)
            # a value that is configured belongs to the configuration that is showing, not to the base document
            cell = self._config_cells()
            if cell:
                for k in list(new):
                    key = f"param:{fid}:{k}"
                    if key in cell["keys"] and new[k] != old.get(k):
                        cell["values"][key] = new[k]
                        new[k] = old.get(k)
            f["params"] = new
        if name is not None:
            f["name"] = name
        if suppressed is not None:
            cell = self._config_cells()
            if cell and f"suppress:{fid}" in cell["keys"]:
                cell["values"][f"suppress:{fid}"] = bool(suppressed)
            else:
                f["suppressed"] = bool(suppressed)
                if not f["suppressed"]:
                    f.pop("suppressed")
        self._changed()

    def delete_feature(self, fid: str, checkpoint=True):
        i = self.index(fid)
        if checkpoint:
            self._checkpoint()
        self.features.pop(i)
        rb = self.data.get("rollback")
        if rb is not None and i < rb:
            self.data["rollback"] = rb - 1
        self._changed()

    def move_feature(self, fid: str, index: int):
        i = self.index(fid)
        self._checkpoint()
        f = self.features.pop(i)
        self.features.insert(max(0, min(index, len(self.features))), f)
        self._changed()

    def set_rollback(self, index: int | None):
        if index is not None and index >= len(self.features):
            index = None
        self.data["rollback"] = index
        self._changed()

    # ---------------------------------------------------------------- variables
    def set_variable(self, name: str, expr: str, comment: str | None = None, checkpoint=True):
        name = name.lstrip("#").strip()
        if not name.replace("_", "a").isalnum() or name[0].isdigit():
            raise DocError("variable names use letters, digits and _ and cannot start with a digit")
        if checkpoint:
            self._checkpoint()
        cell = self._config_cells()
        for v in self.data["variables"]:
            if v["name"] == name:
                if cell and f"variable:{name}" in cell["keys"]:
                    cell["values"][f"variable:{name}"] = str(expr)
                else:
                    v["expr"] = str(expr)
                if comment is not None:
                    v["comment"] = comment
                break
        else:
            self.data["variables"].append({"name": name, "expr": str(expr), "comment": comment or ""})
        self._changed()

    def delete_variable(self, name: str):
        self._checkpoint()
        self.data["variables"] = [v for v in self.data["variables"] if v["name"] != name.lstrip("#")]
        self._changed()

    def rename_variable(self, old: str, new: str):
        self._checkpoint()
        for v in self.data["variables"]:
            if v["name"] == old:
                v["name"] = new
        self._changed()

    # ---------------------------------------------------------------- body properties (name, colour, material, visibility)
    def set_body_prop(self, bid: str, checkpoint=True, **props):
        if checkpoint:
            self._checkpoint()
        d = self.data.setdefault("bodies", {}).setdefault(bid, {})
        for k, v in props.items():
            if v is None:
                d.pop(k, None)
            else:
                d[k] = v
        self._changed()

    # ---------------------------------------------------------------- studies
    def studies(self) -> list:
        return self.data.setdefault("studies", [])

    def add_study(self, study: dict) -> str:
        self._checkpoint()
        sid = f"s{self.data['next_id']}"
        self.data["next_id"] += 1
        study = dict(study)
        study["id"] = sid
        study.setdefault("name", f"{study.get('type', 'study').title()} study {len(self.studies()) + 1}")
        self.studies().append(study)
        self._changed()
        return sid

    def update_study(self, sid: str, patch: dict, checkpoint=True):
        if checkpoint:
            self._checkpoint()
        for s in self.studies():
            if s["id"] == sid:
                s.update(patch)
                self._changed()
                return
        raise DocError(f"no study '{sid}'")

    def delete_study(self, sid: str):
        self._checkpoint()
        self.data["studies"] = [s for s in self.studies() if s["id"] != sid]
        self._changed()

    def study(self, sid: str) -> dict:
        for s in self.studies():
            if s["id"] == sid:
                return s
        raise DocError(f"no study '{sid}'")
