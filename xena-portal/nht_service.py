# -*- coding: utf-8 -*-
"""v34.14.10 (2026-12-20): standalone NHT reply-bot service.

The bot used to run INSIDE the portal's gunicorn worker (v34.14.0). Live
memory forensics (2026-12-19/20) showed the portal's anonymous RSS grows
~170-240MB per 15-minute sync cycle with the bot in-process, forcing the
watchdog to recycle the worker every ~900s and causing two hard OOM kills.
The bot itself is outbound-only (lark-oapi WebSocket client + 60s poller +
raw-requests HTTP to open.feishu.cn) -- it needs no inbound traffic from the
portal, no shared memory, nothing. So it now runs as its OWN Render Web
Service with the SAME logic, SAME NHT base/table, SAME env secrets:

    Render -> New Web Service -> same repo/branch
    Build command:  pip install -r xena-portal/requirements.txt
    Start command:  python xena-portal/nht_service.py
    Env:            NHT_FEISHU_APP_ID + NHT_FEISHU_APP_SECRET (same values)
    (NHT_BASE_TOKEN / NHT_TABLE_ID / NHT_EVID_TABLE_ID / poll cadence all
     have correct defaults baked into api/nht_reply_bot.py.)

This wrapper is stdlib-only. It does exactly two things:
  1. starts the bot (identical start_bot() call the portal used to make), and
  2. serves a 200 JSON health endpoint on $PORT so Render's health check
     passes and the free-tier instance stays up (pair with a 5-min external
     ping, e.g. cron-job.org, to prevent sleep).
"""
import json
import logging
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
log = logging.getLogger("nht_service")

_HERE = os.path.dirname(os.path.abspath(__file__))
# api/ has no __init__.py; the bot module is imported by filename from there.
sys.path.insert(0, os.path.join(_HERE, "api"))

_started = False
_start_error = None


def _start():
    global _started, _start_error
    try:
        from nht_reply_bot import start_bot
    except Exception as e:
        _start_error = "import_failed: %s" % str(e)[:200]
        log.exception("nht_service: failed to import nht_reply_bot")
        return
    try:
        start_bot()  # idempotent; no-ops (with a warning) when env is missing
        _started = True
        log.info("nht_service: start_bot() returned")
    except Exception as e:
        _start_error = "start_failed: %s" % str(e)[:200]
        log.exception("nht_service: start_bot() raised")


class _Handler(BaseHTTPRequestHandler):
    def _reply(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802 (stdlib naming)
        if self.path in ("/", "/healthz", "/api/health"):
            self._reply(200, {
                "ok": True,
                "service": "nht-reply-bot",
                "build": "v34.14.10 nht-bot-external 2026-12-20",
                "bot_started": _started,
                "start_error": _start_error,
                "uptime_s": round(time.time() - _T0, 1),
            })
        else:
            self._reply(404, {"ok": False, "error": "not found"})

    def do_HEAD(self):  # Render health checks may use HEAD
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):  # keep the log clean
        pass


def _heartbeat():
    while True:
        try:
            log.info("nht_service alive: bot_started=%s start_error=%s uptime_s=%d",
                     _started, _start_error, int(time.time() - _T0))
        except Exception:
            pass
        time.sleep(300)


_T0 = time.time()

if __name__ == "__main__":
    if not (os.environ.get("NHT_FEISHU_APP_ID") and os.environ.get("NHT_FEISHU_APP_SECRET")):
        log.error("nht_service: NHT_FEISHU_APP_ID / NHT_FEISHU_APP_SECRET not set -- "
                  "the bot cannot start. Set them in this service's Environment tab.")
    threading.Thread(target=_start, daemon=True).start()
    threading.Thread(target=_heartbeat, daemon=True).start()
    port = int(os.environ.get("PORT", "10000"))
    log.info("nht_service: health endpoint listening on :%d", port)
    ThreadingHTTPServer(("0.0.0.0", port), _Handler).serve_forever()
