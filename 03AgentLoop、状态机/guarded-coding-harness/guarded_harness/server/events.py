from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from pathlib import Path

from guarded_harness.audit import AuditLog


async def stream_audit(
    audit_path: Path,
    *,
    after_seq: int,
    follow: bool,
) -> AsyncGenerator[str, None]:
    log = AuditLog(audit_path)
    cursor = after_seq
    heartbeat_at = 0.0
    while True:
        events = await asyncio.to_thread(log.read, after_seq=cursor)
        for item in events:
            cursor = item.seq
            payload = json.dumps(item.to_dict(), ensure_ascii=False)
            yield f"id: {item.seq}\nevent: {item.event}\ndata: {payload}\n\n"
        if not follow:
            return
        now = asyncio.get_running_loop().time()
        if now - heartbeat_at > 15:
            heartbeat_at = now
            yield ": heartbeat\n\n"
        await asyncio.sleep(0.25)
