"""Derive: bring parts in from another Part Studio (of this document or of another document file).

The derived parts follow their source: when the source Part Studio changes, this feature is rebuilt (its cache key
carries a token of the source, see `cache_token` below and Engine.regen)."""
import os

from ..feature import feature, P, FeatureError


def _source(ctx_doc, p_doc, p_tab, p_config=None):
    get = ctx_doc.get("_studio")
    if get is None:
        raise FeatureError("Derive needs the application (no other Part Studios are reachable here)")
    doc = (p_doc or "").strip() or None
    if doc:
        doc = os.path.expanduser(doc)
        if not os.path.isabs(doc) and ctx_doc.get("_dir"):
            doc = os.path.join(ctx_doc["_dir"], doc)
        if not os.path.exists(doc):
            raise FeatureError(f"document not found: {doc}", "doc")
    try:
        return get((p_tab or "").strip() or None, doc, config=(p_config or "").strip() or None)
    except FeatureError:
        raise
    except Exception as e:  # noqa: BLE001
        raise FeatureError(f"cannot read the source Part Studio: {e}", "tab") from e


@feature("derive", "Derive", category="Create", icon="derive", params=[
    P.string("doc", "Document file (blank = this document)", ""),
    P.string("tab", "Part Studio (its tab id or name)", ""),
    P.string("parts", "Parts, comma separated (blank = all)", ""),
    P.string("config", "Configuration of the source (blank = the one showing there)", ""),
], description="Bring parts in from another Part Studio or another document. They update when the original changes.")
def derive(ctx, p):
    src = _source(ctx.doc, p.doc, p.tab, p.config)
    if src.get("self"):
        raise FeatureError("pick a different Part Studio: this one cannot derive from itself", "tab")
    state, props = src["state"], src.get("props") or {}
    want = [x.strip() for x in str(p.parts or "").split(",") if x.strip()]
    made = 0
    for body in state.bodies.values():
        shown = (props.get(body.id) or {}).get("name") or body.name
        if want and body.id not in want and shown not in want:
            continue
        names = {}
        for f in body.faces():
            nm = body.names.get(hash(f))
            if nm:
                names[hash(f)] = f"{ctx.fid}/{nm}"
        tags = dict(body.tags)
        tags["derived"] = f"{src.get('name', '')}/{shown}"
        ctx.add_body(body.shape, names=names, name=shown, tags=tags, kind=body.kind)
        made += 1
    if not made:
        raise FeatureError("nothing to derive: the source has no such parts" if want else "the source Part Studio has no parts", "parts")
    ctx.info["derived"] = made
    ctx.info["source"] = src.get("name", "")


def _token(f, doc):
    get = doc.get("_studio")
    if get is None:
        return ""
    p = f.get("params", {})
    try:
        d = (p.get("doc") or "").strip() or None
        if d:
            d = os.path.expanduser(d)
            if not os.path.isabs(d) and doc.get("_dir"):
                d = os.path.join(doc["_dir"], d)
        return get((p.get("tab") or "").strip() or None, d, token_only=True, config=(p.get("config") or "").strip() or None)["token"]
    except Exception as e:  # noqa: BLE001
        return f"error:{e}"


derive.cache_token = _token
