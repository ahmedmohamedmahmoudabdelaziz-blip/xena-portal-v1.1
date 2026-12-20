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
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# v34.14.14: parent-death guarantee INSIDE the child. The worker used to set
# PR_SET_PDEATHSIG via Popen(preexec_fn=...) -- but fork+preexec from the
# multithreaded gthread worker can deadlock glibc locks (child hangs in
# preexec, parent blocks on the error pipe forever). Setting pdeathsig HERE
# (in the child, after exec) has no fork hazard; the spawn thread is the
# supervisor daemon, which lives as long as the worker process.
try:
    import ctypes
    ctypes.CDLL("libc.so.6").prctl(1, 9)  # PR_SET_PDEATHSIG, SIGKILL
    # v34.14.18: same arena cap as the worker (M_ARENA_MAX = -8, value 2) --
    # the bot is a second long-lived glibc process inside the SAME 512MB
    # cgroup, so its arenas must return freed memory too. No-op off glibc.
    ctypes.CDLL("libc.so.6").mallopt(-8, 2)
except Exception:
    pass

_PPID = os.getppid()
if _PPID == 1:
    # parent already died between fork and here (reparented to init)
    sys.stderr.write("bot_runner: parent already dead at start, exiting\n")
    raise SystemExit(4)


def _parent_watch():
    """ppid watchdog: if the worker dies and this child gets reparented,
    pdeathsig may not fire on every kernel config -- exit instead of
    becoming an orphaned duplicate bot (double cards)."""
    while True:
        time.sleep(5)
        try:
            if os.getppid() != _PPID:
                os._exit(0)
        except Exception:
            pass


threading.Thread(target=_parent_watch, daemon=True).start()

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
