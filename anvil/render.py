"""Screenshots of the model: from a connected UI when there is one, else from a headless Chrome."""
from __future__ import annotations

import asyncio
import uuid


async def render(session, opts: dict, broadcast) -> bytes:
    def viewers():
        return [ws for ws in session.clients if str(getattr(ws.state, "role", "ui")) in ("ui", "headless")]

    ui = viewers()
    if not ui:
        from . import headless
        await headless.ensure(session)
        for _ in range(150):
            ui = viewers()
            if ui:
                break
            await asyncio.sleep(0.1)
        if not ui:
            raise RuntimeError("no viewer available (could not start headless Chrome)")
    # prefer a headless viewer for renders so the user's camera is left alone, unless asked for their view
    target = None
    if not opts.get("user_view"):
        target = next((ws for ws in ui if str(getattr(ws.state, "role", "")) == "headless"), None)
    target = target or ui[0]
    sid = uuid.uuid4().hex
    fut = asyncio.get_running_loop().create_future()
    session.shots[sid] = fut
    await target.send_json({"type": "shot", "id": sid, "opts": opts})
    try:
        return await asyncio.wait_for(fut, timeout=float(opts.get("timeout", 30)))
    finally:
        session.shots.pop(sid, None)
