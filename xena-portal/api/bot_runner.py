# -*- coding: utf-8 -*-
"""v34.14.11 (2026-12-20): NHT bot child-process entrypoint.

Ahmed's Render account can't create new services (no payment method), so the
v34.14.10 separate-service plan was replaced by an in-place sandbox: the
portal worker spawns THIS file as a child process. The bot inside runs the
identical v19 logic (WebSocket listener + 60s poller + evidence images,
same NHT base/tables/secrets). The parent supervises it: respawn on death,
kill+respawn when its RSS crosses NHT_BOT_MAX_MB (default 140). Bot memory
can no longer recycle or OOM the web worker, and PR_SET_PDEATHSIG ties this
child to the worker's life (no orphaned duplicates after a worker recycle).

Nothing here binds a port -- only the portal worker serves HTTP.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from nht_reply_bot import start_bot  # noqa: E402

_bot = start_bot()  # idempotent; None when the NHT env is absent

if _bot is None:
    # v34.14.13: exit LOUDLY instead of idling invisibly -- the parent's
    # supervisor logs nht_bot_died and surfaces the failure in /api/health
    # (nht.last_error), instead of a live-but-useless process.
    sys.stderr.write("bot_runner: NHT env missing, exiting\n")
    raise SystemExit(3)

while True:
    time.sleep(3600)
