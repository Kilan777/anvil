"""The in-app Claude panel's back end: runs the Claude Code CLI headless with the Anvil MCP tools.

    await send(session, {"text": ..., "selection": [{"ref", "label"}], "model": "fast"|"balanced"|"best"}, broadcast)
    await warm(session, {"model": ...});  await stop(session);  history(session);  await reset(session)

One `claude -p --input-format stream-json --output-format stream-json` process is kept per conversation and fed one
JSON line per message, so a message does not pay the CLI's start-up (about 2.5 s) or its exit.  `warm` starts that
process ahead of the first message (the panel calls it when it opens and when the model choice changes); an idle
process is stopped after `ANVIL_CLAUDE_IDLE` seconds and started again by the next `warm` / `send`, resuming the same
conversation (`--resume`).  The process is wired to `anvil/mcp_server.py` pointed at THIS server, with only those
tools, a system prompt of its own (the Anvil guide + the feature reference built from the registry; none of Claude
Code's coding prompt) and none of the user's Claude Code settings, hooks, plugins or other MCP servers.

Every message starts with an `<anvil_context>` block (the document's variables, features and parts; the selection), so
Claude needs no call to find out what is open.  The CLI's JSON events are turned into UI events and broadcast over the
WebSocket as `{type: "claude", event: ...}`:

    user         {text, selection: [labels]}           the message as the user sent it
    status       {text}                                 transient ("Thinking…")
    text         {id, delta} | {id, text}               streamed text, then the finished block (same id)
    tool         {id, name, summary, steps?, input?, partial?}   a tool call; sent with partial=true while Claude is
                                                        still writing it (same id), then once complete with its input
    tool_result  {id, ok, brief, text, image?}          its answer (image = URL of a render Claude looked at)
    done         {ok, stopped?, cost?, turns?, ms?, model?}   the turn is over (ms = wall time since the message was sent)
    error        {text}
    reset        {}                                     the conversation was cleared

The transcript (everything but deltas, partial tool calls and status) is kept per document in `~/.anvil/chats/` (or
`$ANVIL_CHATS`), with the CLI session id, so the conversation continues across messages, page reloads and server
restarts.  User text never passes through a shell: the CLI is started with an argument list and messages go to its
stdin as JSON.

Settings (environment of the Anvil server): `ANVIL_CLAUDE_MODEL` (default choice: fast, balanced, best, or any model
name, optionally `name@effort`), `ANVIL_CLAUDE_EFFORT` (effort for a model name given without one), `ANVIL_CLAUDE_BIN`, `ANVIL_CHATS`,
`ANVIL_CLAUDE_IDLE` (seconds an unused process is kept, default 900), `ANVIL_CLAUDE_USER_SETTINGS=1` (load the user's
Claude Code settings and hooks into the panel's sessions after all).
"""
from __future__ import annotations

import asyncio
import atexit
import base64
import ctypes
import hashlib
import json
import os
import shutil
import signal
import sys
import time

from . import headless

CHATS_DIR = os.path.expanduser(os.environ.get("ANVIL_CHATS", "~/.anvil/chats"))
HERE = os.path.dirname(os.path.abspath(__file__))
MAX_RESULT_TEXT = 6000
MAX_INPUT_JSON = 12000
IDLE_SECONDS = float(os.environ.get("ANVIL_CLAUDE_IDLE", 900))
TRACE = os.environ.get("ANVIL_CLAUDE_TRACE")          # a file: every line to / from the CLI with a timestamp (for timing work)


def _trace(tag: str, line):
    if TRACE:
        try:
            with open(TRACE, "a", encoding="utf-8") as f:
                f.write(f"{time.time():.3f}\t{tag}\t{line if isinstance(line, str) else line.decode(errors='replace').rstrip()}\n")
        except OSError:
            pass

# The panel's model choices.  Measured on the prompts in docs/claude.md ("Speed"): see there for why these.
MODELS = [
    {"id": "fast", "label": "Fast", "model": "claude-haiku-5-5", "effort": "low", "hint": "quickest; fine for simple, clearly worded changes"},
    {"id": "balanced", "label": "Balanced", "model": "claude-sonnet-5-5", "effort": "low", "hint": "the default: quick and reliable on everyday modelling"},
    {"id": "best", "label": "Best", "model": "claude-opus-5-5", "effort": "medium", "hint": "slower and more careful: questions the design, for hard geometry and simulations"},
]
DEFAULT_MODEL = "balanced"

PANEL_PROMPT = """
## You are in the Anvil side panel
You are Claude, built into the Anvil window: the user is looking at the model next to this chat and sees every change
you make the moment a tool call lands. They are waiting, so be quick: go straight to the tool calls, use as few as the
job needs (one `anvil_batch` for a whole build), and do not narrate before or between them.
- Every message starts with an `<anvil_context>` block written by the app: the open document (variables, features with
  their parameters, parts with sizes) and what the user has selected in the viewport. It is current, so do not call
  `anvil_overview` to find out what is there. "This", "these", "here", "that hole" refer to the selection; each selected
  item comes with a reference you can pass to the tools unchanged and, for faces and edges, the feature that made it
  (edit that feature to change it).
- Work on the document that is open (do not create or open another unless asked).
- The user sees the model, and the tool answers give you status, volume and size, so `anvil_render` is only for when
  the user asks to see something or the numbers cannot tell you whether the shape is right (then one picture).
- Answer in one to three short sentences: what you did, the numbers that matter, anything you assumed or the user must
  decide. Light Markdown only (bold, `code`). State results as the facts the tools gave you. Do not paste tool output
  or list the calls, and never tell the user that you did not render or look at the model: they are looking at it.
- If the user asks a question about the model, answer it from the context block or the tools (measure, mass
  properties) rather than guessing.
"""


def claude_exe() -> str | None:
    p = os.environ.get("ANVIL_CLAUDE_BIN")
    if p and os.path.exists(p):
        return p
    p = shutil.which("claude")
    if p:
        return p
    for cand in ("~/.local/bin/claude", "~/.claude/local/claude", "/usr/local/bin/claude"):
        c = os.path.expanduser(cand)
        if os.path.exists(c):
            return c
    return None


# --------------------------------------------------------------------------- model choice
def model_choices() -> list:
    """The picker's entries; a model name in ANVIL_CLAUDE_MODEL adds a fourth one."""
    out = [dict(m) for m in MODELS]
    env = os.environ.get("ANVIL_CLAUDE_MODEL", "").strip()
    if env and env not in {m["id"] for m in out}:
        out.append({**_named(env), "id": "custom", "hint": "set with ANVIL_CLAUDE_MODEL"})
    return out


def default_choice() -> str:
    env = os.environ.get("ANVIL_CLAUDE_MODEL", "").strip()
    if env:
        return env if env in {m["id"] for m in MODELS} else "custom"
    return DEFAULT_MODEL


_last_choice: str | None = None       # what the panel asked for last (used when a request names no model)


def model_spec(choice=None) -> dict:
    """{"id", "label", "model", "effort"} for a picker id (or a plain model name); None = the current choice."""
    global _last_choice
    by_id = {m["id"]: m for m in model_choices()}
    if choice and choice in by_id:
        _last_choice = choice
        return by_id[choice]
    if choice:                                  # a model name or alias given directly, optionally "name@effort"
        return _named(str(choice))
    return by_id.get(_last_choice) or by_id[default_choice()]


def _named(name: str) -> dict:
    model, _, effort = name.partition("@")
    return {"id": name, "label": name, "model": model, "effort": effort or os.environ.get("ANVIL_CLAUDE_EFFORT") or None}


# --------------------------------------------------------------------------- what the CLI is started with
def _defs() -> dict:
    """The feature definitions as /api/defs gives them (straight from the registry: this runs inside the server)."""
    from . import feature as F
    if not F.REGISTRY:
        F.load_builtin()
    return {"features": {k: json.loads(json.dumps(v.to_json(), default=str)) for k, v in F.REGISTRY.items()}}


def system_prompt() -> str:
    try:
        with open(os.path.join(HERE, "claude_prompt.md"), encoding="utf-8") as f:
            guide = f.read()
    except OSError:
        guide = ""
    try:                                   # notes for local features that are not part of the repository
        with open(os.path.join(HERE, "claude_prompt.local.md"), encoding="utf-8") as f:
            guide += "\n" + f.read()
    except OSError:
        pass
    try:
        from . import mcp_server as M
        ref = "\n" + M.REFERENCE_HEAD + M.feature_reference(_defs()) + "\n"
    except Exception:  # noqa: BLE001
        ref = ""
    return guide + ref + PANEL_PROMPT


def mcp_config() -> str:
    return json.dumps({"mcpServers": {"anvil": {
        "command": sys.executable, "args": [os.path.join(HERE, "mcp_server.py")],
        "env": {"ANVIL_URL": headless.server_url(), "ANVIL_PANEL": "1",
                **({"ANVIL_MCP_TRACE": TRACE + ".tools"} if TRACE else {})}}}})


def _args(exe: str, spec: dict, resume: str | None) -> list:
    a = [exe, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
         "--mcp-config", mcp_config(), "--strict-mcp-config", "--allowedTools", "mcp__anvil", "--tools", "",
         "--disable-slash-commands", "--system-prompt", system_prompt()]
    if os.environ.get("ANVIL_CLAUDE_USER_SETTINGS") != "1":
        a += ["--setting-sources", ""]            # no user / project settings: no hooks, plugins or extra context
    if spec.get("model"):
        a += ["--model", str(spec["model"])]
    if spec.get("effort"):
        a += ["--effort", str(spec["effort"])]
    if resume:
        a += ["--resume", resume]
    return a


# --------------------------------------------------------------------------- per-document conversation
def doc_key(session) -> str:
    return session.doc.path or f"unsaved:{session.doc.data.get('name', 'Untitled')}"


def _slug(key: str) -> str:
    return hashlib.sha1(key.encode()).hexdigest()[:16]


class Chat:
    def __init__(self):
        self.key: str | None = None
        self.events: list = []
        self.session_id: str | None = None
        self.cli: Cli | None = None       # the long-lived CLI process of this conversation
        self.task = None
        self.running = False
        self.stopping = False
        self.broadcast = None
        self.images = 0
        self.ctx_sig: str | None = None   # the document as Claude last saw it (hash of its summary)
        self.lock = asyncio.Lock()        # starting / replacing the process

    # ---- persistence
    def path(self) -> str:
        return os.path.join(CHATS_DIR, _slug(self.key) + ".json")

    def image_dir(self) -> str:
        return os.path.join(CHATS_DIR, _slug(self.key))

    def load(self, key: str, carry_from: str | None = None):
        self.key = key
        self.events, self.session_id, self.images, self.ctx_sig = [], None, 0, None
        p = self.path()
        if not os.path.exists(p) and carry_from:            # the document got its first file name: keep its conversation
            old = os.path.join(CHATS_DIR, _slug(carry_from) + ".json")
            if os.path.exists(old):
                try:
                    os.replace(old, p)
                    if os.path.isdir(os.path.join(CHATS_DIR, _slug(carry_from))):
                        os.replace(os.path.join(CHATS_DIR, _slug(carry_from)), self.image_dir())
                except OSError:
                    pass
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
            self.events = d.get("events", [])
            self.session_id = d.get("session_id")
            self.images = int(d.get("images", 0))
        except (OSError, ValueError):
            pass

    def save(self):
        if not self.key:
            return
        try:
            os.makedirs(CHATS_DIR, exist_ok=True)
            tmp = self.path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"doc": self.key, "session_id": self.session_id, "images": self.images, "events": self.events[-2000:]}, f)
            os.replace(tmp, self.path())
        except OSError:
            pass

    # ---- events
    async def emit(self, ev: dict, store=True):
        ev = dict(ev)
        if store:
            ev.setdefault("ts", round(time.time(), 1))
            self.events.append(ev)
            self.save()
        if self.broadcast:
            try:
                await self.broadcast({"type": "claude", **ev})
            except Exception:  # noqa: BLE001
                pass


def _chat(session) -> Chat:
    """The conversation of the document that is open now."""
    chat = session.claude
    if not isinstance(chat, Chat):
        chat = session.claude = Chat()
    key = doc_key(session)
    if chat.key != key and not chat.running:
        unsaved = chat.key if (chat.key or "").startswith("unsaved:") and not key.startswith("unsaved:") else None
        if chat.cli is not None and not unsaved:
            chat.cli.kill()                       # that process holds another document's conversation
            chat.cli = None
        chat.load(key, carry_from=unsaved)
        if unsaved and chat.cli is not None:
            chat.cli.key = key                    # same conversation, the document just got its file name
    return chat


# --------------------------------------------------------------------------- context for a message
def _n(x) -> str:
    try:
        s = f"{float(x):.3f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        return str(x)
    return "0" if s in ("-0", "") else s


def _vec(v) -> str:
    return "(" + ", ".join(_n(c) for c in v) + ")"


def _describe_selection(session, sel: list) -> list:
    """One line per selected item: what it is, the feature behind it, and a reference Claude can use."""
    feats = {f["id"]: f for f in session.doc.data.get("features", [])}

    def owner(name):
        f = feats.get((name or "").split("/")[0])
        return f" — made by feature {f['id']} ({f['type']} \"{f['name']}\")" if f else ""

    out = []
    for i, item in enumerate(sel[:24], 1):
        ref = item.get("ref") if isinstance(item, dict) else None
        label = (item.get("label") if isinstance(item, dict) else None) or "item"
        if not isinstance(ref, dict):
            continue
        t = ref.get("t")
        line = f"{i}. {label}"
        try:
            if t in ("face", "edge", "vertex"):
                found = session.query(ref, 1)
                if found:
                    r = found[0]
                    handle = f"{r['kind']}:{r['body']}:{r['index']}"
                    if t == "face":
                        line += f": {r['type']} face, area {_n(r['area'])} mm², centre {_vec(r['c'])}"
                        if r.get("n") and r["type"] == "plane":
                            line += f", normal {_vec(r['n'])}"
                        if r.get("r") is not None:
                            line += f", radius {_n(r['r'])} (Ø {_n(2 * r['r'])})"
                        line += owner(r.get("name"))
                    elif t == "edge":
                        line += f": {r['type']} edge, length {_n(r['len'])} mm, centre {_vec(r['c'])}"
                        if r.get("r") is not None:
                            line += f", radius {_n(r['r'])}"
                        names = r.get("faces") or []
                        line += f", between faces {' & '.join(names)}"
                    else:
                        line += f": vertex at {_vec(r['p'])}"
                    line += f" — reference \"{handle}\" (valid until the model changes) or {json.dumps(r.get('ref', ref))}"
                else:
                    line += f" — reference {json.dumps(ref)}"
            elif t == "body":
                line += f": part {ref.get('id')} — reference \"{ref.get('id')}\""
            elif t == "sketch":
                line += f": sketch {ref.get('id')} — reference \"{ref.get('id')}\""
            elif t == "region":
                line += f": region \"{ref.get('key')}\" of sketch {ref.get('sketch')} — reference \"{ref.get('sketch')}:region:{ref.get('key')}\""
            elif t in ("skpoint", "skedge"):
                line += f": {'point' if t == 'skpoint' else 'curve'} {ref.get('id')} of sketch {ref.get('sketch')} — reference \"{ref.get('sketch')}:{ref.get('id')}\""
            elif t in ("plane", "axis"):
                line += f": {t} {ref.get('id')} — reference \"{ref.get('id')}\""
            else:
                line += f" — reference {json.dumps(ref)}"
        except Exception:  # noqa: BLE001
            line += f" — reference {json.dumps(ref)}"
        out.append(line)
    if len(sel) > 24:
        out.append(f"… and {len(sel) - 24} more selected items")
    return out


def _doc_text(session) -> str:
    """The document at a glance, as `anvil_overview` prints it (minus the list of feature types)."""
    from . import mcp_server as M
    d = session.describe("normal")
    d["units"] = session.doc.data.get("units") or "mm"
    try:                                                    # which tab is open; in an assembly, what is in it
        from . import assembly
        d["workspace"] = assembly.claude_summary(session)
    except Exception:  # noqa: BLE001
        pass
    return M.overview_text(d, _defs(), feature_types=False, max_features=60)


def _sig(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()


def build_prompt(session, body: dict, chat: Chat | None = None) -> str:
    """The message as Claude gets it: an <anvil_context> block (document, selection), then the user's text."""
    try:
        doc = _doc_text(session)
    except Exception:  # noqa: BLE001
        d = session.doc.data
        doc = f"Anvil document \"{d.get('name')}\" — {len(d.get('features', []))} feature(s)."
    if chat is not None and chat.session_id and chat.ctx_sig == _sig(doc):
        lines = ["The document is exactly as you left it after your last reply."]
    else:
        lines = ["The open document right now:", doc]
    sel = body.get("selection") or []
    if sel:
        desc = _describe_selection(session, sel)
        if desc:
            lines.append("Selected in the viewport:")
            lines.extend(desc)
    else:
        lines.append("Nothing is selected in the viewport.")
    view = body.get("view")
    if isinstance(view, str) and view:
        lines.append(f"The user is looking at the model from: {view}.")
    return "<anvil_context>\n" + "\n".join(lines) + "\n</anvil_context>\n\n" + str(body.get("text", "")).strip()


# --------------------------------------------------------------------------- tool rows
def tool_summary(name: str, inp: dict) -> str:
    g = inp.get if isinstance(inp, dict) else (lambda *_: None)
    try:
        if name == "anvil_add_feature":
            return f"add {g('type')}" + (f" “{g('name')}”" if g("name") else "")
        if name == "anvil_sketch":
            if g("sketch_id"):
                return f"edit sketch {g('sketch_id')}"
            pl = g("plane")
            pl = pl if isinstance(pl, str) else ("a face" if pl else "?")
            kinds = [next(iter(s)) for s in (g("shapes") or []) if isinstance(s, dict) and s]
            return f"sketch on {pl}" + (f": {', '.join(kinds[:4])}" if kinds else "") + (f" “{g('name')}”" if g("name") else "")
        if name == "anvil_update_feature":
            what = ", ".join((g("params") or {}).keys()) or ("suppress" if g("suppressed") else "rename" if g("name") else "")
            return f"update {g('id')}" + (f" ({what})" if what else "")
        if name == "anvil_delete_feature":
            return f"delete {g('id')}"
        if name == "anvil_set_variable":
            return f"delete #{g('name')}" if g("delete") else f"#{g('name')} = {g('expr')}"
        if name == "anvil_batch":
            n = len(g("ops") or [])
            return f"batch of {n} step{'' if n == 1 else 's'}"
        if name == "anvil_undo":
            return "redo" if g("redo") else "undo"
        if name == "anvil_query":
            q = g("q")
            return "query " + (f"{q.get('kind', 'face')}s" if isinstance(q, dict) else str(q))
        if name == "anvil_render":
            v = g("views") or [g("view") or "iso"]
            return "look at the model (" + ", ".join(str(x) for x in v) + ")" + (f", study {g('study')}" if g("study") else "")
        if name == "anvil_overview":
            return "read the model"
        if name == "anvil_feature_help":
            return "read help: " + (g("type") or g("topic") or "index")
        if name == "anvil_get_feature":
            return f"inspect {g('id')}"
        if name == "anvil_measure":
            return "measure"
        if name == "anvil_mass_properties":
            return "mass properties" + (f" in {g('material')}" if g("material") else "")
        if name == "anvil_set_part":
            return f"set part {g('id')}"
        if name == "anvil_export":
            return f"export {str(g('format') or 'step').upper()}"
        if name == "anvil_new":
            return f"new document “{g('name')}”"
        if name == "anvil_open":
            return f"open {g('path')}"
        if name == "anvil_documents":
            return "list documents"
        if name == "anvil_custom_feature":
            return f"custom feature {g('name')}"
        if name == "anvil_study":
            return "delete study" if g("delete") else ("update study " + g("id") if g("id") else f"add {(g('study') or {}).get('type', '')} study")
        if name == "anvil_run_study":
            return f"run study {g('id')}"
        if name == "anvil_op":
            return str(g("op"))
    except Exception:  # noqa: BLE001
        pass
    return name.replace("anvil_", "").replace("_", " ")


def batch_steps(inp: dict) -> list:
    """One short line per step of an anvil_batch call (shown under its row, as the steps are written)."""
    out = []
    ops = inp.get("ops") if isinstance(inp, dict) else None
    for o in ops if isinstance(ops, list) else []:
        if not isinstance(o, dict):
            continue
        t = str(o.get("tool") or o.get("op") or o.get("do") or "").replace("anvil_", "")
        t = {"add": "add_feature", "update": "update_feature", "delete": "delete_feature", "variable": "set_variable", "part": "set_part"}.get(t, t)
        if t:
            out.append(tool_summary("anvil_" + t, {k: v for k, v in o.items() if k not in ("tool", "op", "do")}))
    return out[:40]


def partial_json(buf: str):
    """Best-effort parse of a JSON document that is still being written (a streamed tool input): closes the open
    strings, lists and objects.  Returns None when nothing sensible is there yet."""
    stack, in_str, esc = [], False, False
    cut = 0                                         # length of the prefix that ends after a complete value
    for i, ch in enumerate(buf):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
                cut = i + 1
        elif ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
            cut = i + 1
        elif ch in "}]":
            if stack:
                stack.pop()
            cut = i + 1
    for tail in (buf + ('"' if in_str else ""), buf[:cut]):
        # redo the bracket stack for this prefix, drop a dangling comma / key, then close what is open
        st, s_in, e = [], False, False
        for ch in tail:
            if s_in:
                if e:
                    e = False
                elif ch == "\\":
                    e = True
                elif ch == '"':
                    s_in = False
            elif ch == '"':
                s_in = True
            elif ch in "{[":
                st.append("}" if ch == "{" else "]")
            elif ch in "}]" and st:
                st.pop()
        t = tail.rstrip()
        for _ in range(3):
            t = t.rstrip().rstrip(",").rstrip()
            if t.endswith(":"):                     # a key without its value yet
                k = t.rfind('"', 0, t.rfind('"'))
                t = t[:k] if k >= 0 else t
            else:
                break
        try:
            return json.loads(t + "".join(reversed(st)))
        except ValueError:
            continue
    return None


def _brief(text: str, ok: bool, name: str = "") -> str:
    """A few words for the tool row: "ok", "f2 ok", "4 matches", or the first line of the failure."""
    lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
    first = lines[0].replace("Error executing tool ", "") if lines else ""
    if not ok:
        if first.startswith(name + ": "):
            first = first[len(name) + 2:]
        return first[:160] or "failed"
    if name == "anvil_batch":
        return f"{sum(1 for ln in lines if ln.startswith('step '))} steps ok"
    if name in ("anvil_add_feature", "anvil_sketch", "anvil_update_feature"):
        for ln in lines[:3]:
            head, sep, tail = ln.rpartition("\": ")
            if sep and head.split(" ")[0][:1] == "f":
                fid = head.split(" ")[0]
                status = tail.split(" ")[0].lower()
                return f"{fid} {status}" + (f": {tail.split(' — ', 1)[1][:80]}" if " — " in tail else "")
    if name == "anvil_query" and " match" in first:
        return first.split(" for ")[0]
    if name in ("anvil_render", "anvil_overview", "anvil_feature_help", "anvil_get_feature", "anvil_documents"):
        return "ok"
    return first[:140] or "ok"


# --------------------------------------------------------------------------- the CLI process
_LIVE: set = set()            # every Cli that may still have a process (stopped when the server exits)


def _child_setup():           # the CLI must never outlive the server (even when the server is killed)
    try:
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGTERM)      # PR_SET_PDEATHSIG
    except Exception:  # noqa: BLE001
        pass


class Cli:
    """One long-lived `claude` process: JSON lines in (user messages, control requests), JSON events out."""

    def __init__(self, key: str, spec: dict, resume: str | None):
        self.key, self.spec, self.resume = key, spec, resume
        self.proc = None
        self.sink = None                  # called with every event while a turn runs; None = the process ended
        self.err_tail: list = []
        self.session_id: str | None = None
        self.started = time.time()
        self.last_used = time.time()
        self.messages = 0                 # user messages sent to this process
        self._tasks: list = []

    def alive(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    async def start(self, exe: str):
        work = os.path.join(CHATS_DIR, "workspace")       # a neutral folder: no project files or CLAUDE.md are picked up
        os.makedirs(work, exist_ok=True)
        self.proc = await asyncio.create_subprocess_exec(
            *_args(exe, self.spec, self.resume), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, cwd=work, limit=256 * 1024 * 1024, start_new_session=True, preexec_fn=_child_setup)
        _LIVE.add(self)
        _trace("spawn", f"pid {self.proc.pid} model {self.spec.get('model')} effort {self.spec.get('effort')} resume {self.resume}")
        self._tasks = [asyncio.create_task(self._read()), asyncio.create_task(self._read_err()), asyncio.create_task(self._reap())]

    async def _read(self):
        proc = self.proc
        try:
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                _trace("out", line)
                try:
                    m = json.loads(line)
                except ValueError:
                    continue
                if m.get("type") == "system" and m.get("subtype") == "init" and m.get("session_id"):
                    self.session_id = m["session_id"]
                if self.sink:
                    self.sink(m)
            await proc.wait()
        finally:
            _LIVE.discard(self)
            if self.sink:
                self.sink(None)

    async def _read_err(self):
        while True:
            ln = await self.proc.stderr.readline()
            if not ln:
                break
            self.err_tail.append(ln.decode(errors="replace"))
            del self.err_tail[:-30]

    async def _reap(self):
        """Stop a process nobody has used for a while (the next warm / send starts one again and resumes)."""
        while self.alive():
            await asyncio.sleep(20)
            if self.sink is None and time.time() - self.last_used > IDLE_SECONDS:
                self.kill()
                return

    def write(self, obj: dict):
        self.last_used = time.time()
        _trace("in", json.dumps(obj)[:2000])
        self.proc.stdin.write((json.dumps(obj) + "\n").encode())

    def kill(self):
        proc = self.proc
        if proc is None or proc.returncode is not None:
            return
        try:
            os.killpg(proc.pid, signal.SIGTERM)          # the CLI and the MCP server it started
        except (ProcessLookupError, PermissionError):
            pass

        async def make_sure():
            try:
                await asyncio.wait_for(proc.wait(), 3)
            except asyncio.TimeoutError:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
            except Exception:  # noqa: BLE001
                pass
        try:
            asyncio.get_running_loop().create_task(make_sure())
        except RuntimeError:
            pass


def _shutdown():
    for cli in list(_LIVE):
        try:
            os.killpg(cli.proc.pid, signal.SIGTERM)
        except Exception:  # noqa: BLE001
            pass


atexit.register(_shutdown)


async def _ensure_cli(chat: Chat, exe: str, spec: dict) -> Cli:
    """The conversation's process for this model choice, started (resuming the stored conversation) when needed."""
    async with chat.lock:
        cli = chat.cli
        if cli is not None and cli.alive() and cli.key == chat.key and cli.spec == spec:
            cli.last_used = time.time()
            return cli
        if cli is not None:
            if cli.session_id:
                chat.session_id = cli.session_id
            cli.kill()
        cli = chat.cli = Cli(chat.key, spec, chat.session_id)
        await cli.start(exe)
        return cli


async def warm(session, body: dict | None = None) -> dict:
    """Start the conversation's CLI process ahead of the first message (no request is made, so it costs nothing)."""
    spec = model_spec((body or {}).get("model"))
    exe = claude_exe()
    chat = _chat(session)
    out = {"ok": True, "available": exe is not None, "model": spec["id"], "warm": False}
    if exe and not chat.running and chat.key == doc_key(session):
        cli = await _ensure_cli(chat, exe, spec)
        out["warm"] = True
        out["age"] = round(time.time() - cli.started, 1)
    return out


async def send(session, body: dict, broadcast) -> dict:
    t0 = time.time()
    text = str((body or {}).get("text", "")).strip()
    if not text:
        raise RuntimeError("write a message first")
    exe = claude_exe()
    if not exe:
        raise RuntimeError("the Claude Code CLI (`claude`) was not found on this machine; install it or set ANVIL_CLAUDE_BIN")
    chat = _chat(session)
    if chat.running:
        raise RuntimeError("Claude is still working on the last message (stop it first)")
    if chat.key != doc_key(session):
        chat.load(doc_key(session))
    spec = model_spec(body.get("model"))
    chat.broadcast = broadcast
    chat.running, chat.stopping = True, False
    labels = [str(s.get("label", "")) for s in (body.get("selection") or []) if isinstance(s, dict)][:24]
    await chat.emit({"event": "user", "text": text, "selection": labels})
    chat.task = asyncio.create_task(_run(session, chat, exe, body, spec, t0))
    return {"ok": True, "running": True, "model": spec["id"]}


async def _run(session, chat: Chat, exe: str, body: dict, spec: dict, t0: float):
    result = None
    try:
        start = asyncio.create_task(_ensure_cli(chat, exe, spec))        # (already running when the panel warmed it)
        try:
            prompt = await asyncio.to_thread(build_prompt, session, body, chat)
        except Exception:  # noqa: BLE001
            prompt = str(body.get("text", "")).strip()
        cli = await start
        for attempt in (0, 1):
            result = await _turn(chat, cli, prompt)
            if result.get("retry") and attempt == 0 and not chat.stopping:
                chat.session_id, chat.ctx_sig = None, None             # the stored conversation is gone: start a fresh one
                cli.kill()
                chat.cli = None
                prompt = await asyncio.to_thread(build_prompt, session, body, chat)
                cli = await _ensure_cli(chat, exe, spec)
                continue
            break
    except Exception as e:  # noqa: BLE001
        result = {"error": f"{type(e).__name__}: {e}"}
    finally:
        chat.running = False
    ms = int((time.time() - t0) * 1000)
    if chat.stopping:
        await chat.emit({"event": "done", "ok": False, "stopped": True, "ms": ms})
    else:
        if result.get("error"):
            await chat.emit({"event": "error", "text": result["error"]})
        await chat.emit({"event": "done", "ok": not result.get("error"), "ms": ms, "model": spec.get("label"),
                         **{k: result[k] for k in ("cost", "turns") if result.get(k) is not None}})
    try:                                                    # what Claude now knows the document to be
        chat.ctx_sig = _sig(await asyncio.to_thread(_doc_text, session)) if not (result or {}).get("error") and not chat.stopping else None
    except Exception:  # noqa: BLE001
        chat.ctx_sig = None


def _tool_event(tid, name: str, inp, partial=False) -> dict:
    ev = {"event": "tool", "id": tid, "name": name, "summary": tool_summary(name, inp) if isinstance(inp, dict) and inp else tool_label(name)}
    if name == "anvil_batch" and isinstance(inp, dict):
        ev["steps"] = batch_steps(inp)
    if partial:                                   # still being written: only say what is certain
        ev["partial"] = True
        if name == "anvil_batch":
            ev["steps"] = ev.get("steps", [])[:-1]            # the last step is incomplete
            n = len(ev["steps"])
            ev["summary"] = "batch" + (f": {n} step{'' if n == 1 else 's'} so far" if n else "")
        elif "None" in ev["summary"] or "?" in ev["summary"]:
            ev["summary"] = tool_label(name)
    else:
        js = json.dumps(inp)
        ev["input"] = inp if len(js) <= MAX_INPUT_JSON else js[:MAX_INPUT_JSON] + "…"
    return ev


def tool_label(name: str) -> str:
    return {"anvil_batch": "batch", "anvil_add_feature": "add feature", "anvil_sketch": "sketch", "anvil_render": "look at the model",
            "anvil_overview": "read the model", "anvil_feature_help": "read help", "anvil_query": "query"}.get(
        name, name.replace("anvil_", "").replace("_", " "))


async def _turn(chat: Chat, cli: Cli, prompt: str) -> dict:
    """Send one user message to the process and relay its events until the result."""
    q: asyncio.Queue = asyncio.Queue()
    cli.sink = q.put_nowait
    out: dict = {}
    pending: dict = {}        # message id -> ids of text blocks already streamed, in order
    cur_msg = None
    blocks: dict = {}         # content block index -> text block id (current message)
    tools: dict = {}          # content block index -> {"id", "name", "buf", "sent", "t"} of a tool call being written
    counter = 0
    got_any = False
    begun = False             # events before this turn's own start (leftovers of an interrupted one) are skipped
    names: dict = {}          # tool call id -> tool name
    fresh = cli.messages == 0
    try:
        if not cli.alive():
            raise BrokenPipeError
        if fresh and time.time() - cli.started < 1.5:
            await chat.emit({"event": "status", "text": "Starting Claude…"}, store=False)
        cli.write({"type": "user", "message": {"role": "user", "content": prompt}})
        cli.messages += 1
        await cli.proc.stdin.drain()
    except (BrokenPipeError, ConnectionResetError, AttributeError):
        q.put_nowait(None)
    try:
        while True:
            m = await q.get()
            if m is None:                     # the process ended
                break
            t = m.get("type")
            if t == "system" and m.get("subtype") == "init":
                begun = True
                if m.get("session_id") and m["session_id"] != chat.session_id:
                    chat.session_id = m["session_id"]
                    chat.save()
                bad = [s for s in m.get("mcp_servers", []) if s.get("name") == "anvil" and s.get("status") not in ("connected", "pending")]
                if bad:
                    await chat.emit({"event": "error", "text": "The Anvil tools did not start for this message (MCP server status: "
                                                               f"{bad[0].get('status')}). Claude can talk but cannot change the model."})
                await chat.emit({"event": "status", "text": "Thinking…"}, store=False)
                continue
            if t == "stream_event" and (m.get("event") or {}).get("type") == "message_start":
                begun = True
            if not begun:
                continue
            if t == "stream_event":
                ev = m.get("event") or {}
                et = ev.get("type")
                if et == "message_start":
                    cur_msg = (ev.get("message") or {}).get("id")
                    blocks, tools = {}, {}
                elif et == "content_block_start":
                    cb = ev.get("content_block") or {}
                    bt = cb.get("type")
                    if bt == "text":
                        counter += 1
                        bid = f"{int(time.time() * 1000):x}-{counter}"
                        blocks[ev.get("index")] = bid
                        pending.setdefault(cur_msg, []).append(bid)
                    elif bt == "thinking":
                        await chat.emit({"event": "status", "text": "Thinking…"}, store=False)
                    elif bt == "tool_use":
                        nm = str(cb.get("name", "")).replace("mcp__anvil__", "")
                        tools[ev.get("index")] = {"id": cb.get("id"), "name": nm, "buf": "", "sent": "", "t": 0.0}
                        got_any = True
                        await chat.emit(_tool_event(cb.get("id"), nm, None, partial=True), store=False)
                elif et == "content_block_delta":
                    d = ev.get("delta") or {}
                    dt = d.get("type")
                    if dt == "text_delta":
                        bid = blocks.get(ev.get("index"))
                        if bid and d.get("text"):
                            got_any = True
                            await chat.emit({"event": "text", "id": bid, "delta": d["text"]}, store=False)
                    elif dt == "input_json_delta":
                        tl = tools.get(ev.get("index"))
                        if tl is not None:
                            tl["buf"] += d.get("partial_json") or ""
                            now = time.time()
                            if now - tl["t"] > 0.15:              # show the call taking shape, a few times a second
                                tl["t"] = now
                                inp = partial_json(tl["buf"])
                                if isinstance(inp, dict) and inp:
                                    pe = _tool_event(tl["id"], tl["name"], inp, partial=True)
                                    sig = json.dumps([pe["summary"], pe.get("steps")])
                                    if sig != tl["sent"]:
                                        tl["sent"] = sig
                                        await chat.emit(pe, store=False)
            elif t == "assistant":
                msg = m.get("message") or {}
                for b in msg.get("content") or []:
                    bt = b.get("type")
                    if bt == "text" and (b.get("text") or "").strip():
                        qd = pending.get(msg.get("id")) or []
                        if qd:
                            bid = qd.pop(0)
                        else:
                            counter += 1
                            bid = f"{int(time.time() * 1000):x}-{counter}"
                        got_any = True
                        await chat.emit({"event": "text", "id": bid, "text": b["text"]})
                    elif bt == "tool_use":
                        name = str(b.get("name", "")).replace("mcp__anvil__", "")
                        got_any = True
                        names[b.get("id")] = name
                        await chat.emit(_tool_event(b.get("id"), name, b.get("input") or {}))
            elif t == "user":
                content = (m.get("message") or {}).get("content")
                for b in content if isinstance(content, list) else []:
                    if b.get("type") != "tool_result":
                        continue
                    c = b.get("content")
                    texts, image = [], None
                    for part in c if isinstance(c, list) else [{"type": "text", "text": str(c or "")}]:
                        if part.get("type") == "text":
                            texts.append(part.get("text", ""))
                        elif part.get("type") == "image" and image is None:
                            image = _save_image(chat, part)
                    text = "\n".join(texts)
                    ok = not b.get("is_error")
                    ev = {"event": "tool_result", "id": b.get("tool_use_id"), "ok": ok, "brief": _brief(text, ok, names.get(b.get("tool_use_id"), "")),
                          "text": text[:MAX_RESULT_TEXT] + ("…" if len(text) > MAX_RESULT_TEXT else "")}
                    if image:
                        ev["image"] = image
                    await chat.emit(ev)
            elif t == "result":
                out = {"cost": m.get("total_cost_usd"), "turns": m.get("num_turns"), "done": True}
                if m.get("is_error") or m.get("subtype") not in (None, "success"):
                    detail = m.get("result") or m.get("subtype") or "the request failed"
                    if isinstance(m.get("errors"), list) and m["errors"]:
                        detail = "; ".join(str(e) for e in m["errors"])
                    out["error"] = str(detail)[:1500]
                break
    finally:
        cli.sink = None
        cli.last_used = time.time()
    if chat.stopping:
        return out
    if not out:                               # the process ended without a result
        tail = "".join(cli.err_tail).strip()
        if cli.resume and not got_any and ("No conversation found" in tail or "session" in tail.lower()):
            return {"retry": True}
        return {"error": (tail[-1200:] or f"the Claude CLI exited with code {cli.proc.returncode if cli.proc else '?'} without an answer")}
    if out.get("error") and cli.resume and not got_any and "No conversation found" in out["error"]:
        return {"retry": True}
    return out


def _save_image(chat: Chat, part: dict) -> str | None:
    try:
        src = part.get("source") or {}
        data = src.get("data") or part.get("data")
        if not data:
            return None
        ext = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}.get(src.get("media_type") or part.get("mimeType") or "image/png", "png")
        os.makedirs(chat.image_dir(), exist_ok=True)
        chat.images += 1
        name = f"{chat.images:04d}.{ext}"
        with open(os.path.join(chat.image_dir(), name), "wb") as f:
            f.write(base64.b64decode(data))
        return f"/api/claude/image/{_slug(chat.key)}/{name}"
    except Exception:  # noqa: BLE001
        return None


def image_path(slug: str, name: str) -> str | None:
    """File behind an image URL handed out in a tool_result event (None when there is no such file)."""
    if not slug.isalnum() or os.path.basename(name) != name or name.startswith("."):
        return None
    p = os.path.join(CHATS_DIR, slug, name)
    return p if os.path.isfile(p) else None


async def stop(session):
    """Interrupt the running turn.  The process stays for the next message; it is replaced when it does not react."""
    chat = _chat(session)
    cli, task = chat.cli, chat.task
    if not chat.running:
        return
    chat.stopping = True
    await chat.emit({"event": "status", "text": "Stopping…"}, store=False)
    try:
        if cli is not None and cli.alive():
            cli.write({"type": "control_request", "request_id": f"stop-{int(time.time() * 1000)}", "request": {"subtype": "interrupt"}})
    except Exception:  # noqa: BLE001
        pass
    if task is None:
        return
    try:
        await asyncio.wait_for(asyncio.shield(task), 1.5)
        return
    except asyncio.TimeoutError:
        pass
    except Exception:  # noqa: BLE001
        return
    if cli is not None:
        cli.kill()                                # ends the turn through the reader (the next message starts a new process)
    try:
        await asyncio.wait_for(asyncio.shield(task), 5)
    except (asyncio.TimeoutError, Exception):  # noqa: BLE001
        pass


def history(session) -> dict:
    chat = _chat(session)
    exe = claude_exe()
    if exe and not chat.running and getattr(session, "loop", None) is not None and (chat.cli is None or not chat.cli.alive()):
        # the panel just opened on this conversation: have the process ready before the first message
        try:
            asyncio.run_coroutine_threadsafe(warm(session, None), session.loop)
        except Exception:  # noqa: BLE001
            pass
    return {"events": chat.events, "running": chat.running, "available": exe is not None,
            "doc": chat.key, "session": bool(chat.session_id), "model": model_spec()["id"],
            "models": [{k: m.get(k) for k in ("id", "label", "hint", "model", "effort")} for m in model_choices()]}


async def reset(session):
    chat = _chat(session)
    if chat.running:
        await stop(session)
    if chat.cli is not None:
        chat.cli.kill()
        chat.cli = None
    chat.events, chat.session_id, chat.ctx_sig = [], None, None
    try:
        if chat.key and os.path.exists(chat.path()):
            os.remove(chat.path())
        if chat.key:
            shutil.rmtree(chat.image_dir(), ignore_errors=True)
    except OSError:
        pass
    chat.images = 0
    if chat.broadcast is None:
        from . import server
        chat.broadcast = server.broadcast
    await chat.emit({"event": "reset"}, store=False)
