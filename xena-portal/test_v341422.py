# -*- coding: utf-8 -*-
"""v34.14.22 pin suite: nht-bot-supervisor-globals.

v34.14.21's loop probe was DECISIVE. Live health showed:
  nht.samples = 0
  nht.last_error = "loop: cannot access local variable '_nht_bot_proc'
                    where it is not associated with a value"
i.e. the supervisor loop raised UnboundLocalError on EVERY iteration
since v34.14.13 (a full week): `_nht_bot_proc = None` in the dead-bot
branch and `_nht_bot_spawn_failures += 1` in the crash-loop branch are
ASSIGNMENTS, which make both names function-local, so `_p =
_nht_bot_proc` at the loop top raised before any sample -- and the
pre-v34.14.21 bare `except Exception: pass` swallowed it silently.
Consequences for the whole week: the 220MB kill-cap never fired,
dead-bot respawn never worked, max-age self-heal never worked, and
bot_rss_mb stayed 0.0 (misattributed to sandbox /proc blocking).

Changes in v34.14.22:
1. _nht_bot_supervisor declares ALL FIVE globals it assigns:
   _nht_bot_rss_mb, _nht_bot_samples, _nht_bot_last_error,
   _nht_bot_proc, _nht_bot_spawn_failures.
2. _NHT_BOT_MAX_MB default 220 -> 320: the bot's NORMAL live RSS is
   ~234MB (health hb_rss_mb 234.6); with the loop fixed, a 220 cap
   would kill+respawn the healthy bot every ~90s forever. Worker anon
   ~120MB + bot ~234MB = ~355MB < 512MB cgroup, so headroom exists.

T1  build tags v34.14.22 (BE + FE)
T2  supervisor globals fix (static anchors)
T3  cap default 320 + comment citing the live measurement
T4  byte-compile all python files
T5  FUNCTIONAL: run the REAL supervisor loop in a thread (fast sleep,
    fake live child, real heartbeat-first rss reader, tempfile
    heartbeat 234.6) -> samples increment, rss_mb = 234.6, last_error
    stays EMPTY. This is the pin that would have caught the
    UnboundLocalError in v34.14.13 -- byte-compile never could.
T6  FUNCTIONAL: same loop with max_mb forced to 220 -> kill_respawn
    fires (documents why the default had to rise to 320).
T7  carried invariants (probe fields, mallopt x2, spawn defer, no
    preexec_fn, local import sys, status refresh).
"""
import os, re, sys, json, time, types, tempfile, threading, py_compile

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(HERE, "api", "index.py")
RUNNER = os.path.join(HERE, "api", "bot_runner.py")
BOT = os.path.join(HERE, "api", "nht_reply_bot.py")
HTML = os.path.join(HERE, "index.html")

src = open(PY, encoding="utf-8").read()
html = open(HTML, encoding="utf-8").read()
runner = open(RUNNER, encoding="utf-8").read()

passed = failed = 0
def check(name, cond):
    global passed, failed
    if cond:
        passed += 1; print("PASS", name)
    else:
        failed += 1; print("FAIL", name)

BUILD = "v34.14.22 nht-bot-supervisor-globals 2026-12-20"
check("T1a backend tag", f'XENA_BUILD = "{BUILD}"' in src)
check("T1b frontend tag", f"window.SAM19_BUILD='{BUILD}';" in html)

# T2: static anchors for the globals fix
sup_m = re.search(r"def _nht_bot_supervisor\(\):(.*?)(?=\ndef _|\Z)", src, re.S)
check("T2a supervisor found", bool(sup_m))
sup = sup_m.group(1) if sup_m else ""
check("T2b v34.14.22 comment documents the UnboundLocalError",
      "v34.14.22" in sup and "UnboundLocalError" in sup)
check("T2c first global line declares rss/samples/last_error",
      "global _nht_bot_rss_mb, _nht_bot_samples, _nht_bot_last_error" in sup)
check("T2d second global line declares proc/spawn_failures",
      "global _nht_bot_proc, _nht_bot_spawn_failures" in sup)
check("T2e loop error still recorded (v34.14.21 kept)",
      '_nht_bot_last_error = "loop: %s" % str(_loop_e)[:150]' in sup)
check("T2f samples still incremented", "_nht_bot_samples += 1" in sup)

# T3: cap default 320
check("T3a cap default is 320",
      '_NHT_BOT_MAX_MB = float(os.environ.get("NHT_BOT_MAX_MB", "320"))' in src)
check("T3b no 220 default left",
      'NHT_BOT_MAX_MB", "220"' not in src)
check("T3c comment cites the live 234MB measurement",
      "~234MB" in src and "320" in src)

# T4: byte-compile
for p in (PY, RUNNER, BOT, os.path.join(HERE, "test_v341422.py")):
    try:
        py_compile.compile(p, doraise=True)
        check("T4 byte-compile " + os.path.basename(p), True)
    except Exception as e:
        check("T4 byte-compile " + os.path.basename(p) + " " + str(e), False)


# ---- T5/T6 functional supervisor-loop harness ----------------------------

class _StubLogger:
    def info(self, *a, **k): pass
    def warning(self, *a, **k): pass
    def error(self, *a, **k): pass

class _FakeProc:
    """A child that stays alive; poll() -> None."""
    def __init__(self, pid=60):
        self.pid = pid
        self.returncode = None
    def poll(self):
        return self.returncode

def _run_supervisor(max_mb, hb_rss, run_seconds=0.6):
    """Exec the REAL _nht_bot_child_rss_mb + _nht_bot_supervisor into one
    namespace, run the supervisor in a daemon thread with 30s sleeps
    shrunk to ~1ms, and return the namespace after run_seconds."""
    rss_fn = re.search(
        r"def _nht_bot_child_rss_mb\(.*?\):(.*?)(?=\ndef _|\Z)", src, re.S)
    sup_fn = re.search(
        r"def _nht_bot_supervisor\(\):(.*?)(?=\ndef _|\Z)", src, re.S)
    hb = tempfile.mktemp(suffix=".json")
    json.dump({"ts": time.time(), "pid": 60, "polls": 3,
               "rss_mb": hb_rss, "rss_peak_mb": 289.0,
               "last_event_ts": None}, open(hb, "w"))
    kills = []
    fast_time = types.SimpleNamespace(time=time.time,
                                      sleep=lambda s: time.sleep(0.001))
    ns = {"os": os, "time": fast_time, "json": json, "logger": _StubLogger(),
          "threading": threading,
          "RUNNING_ON_RENDER": False,
          "_HYDRATE_DONE": threading.Event(),
          "_NHT_BOT_HEARTBEAT": hb,
          "_NHT_BOT_MAX_MB": max_mb,
          "_NHT_BOT_KILL_SAMPLES": 3,
          "_NHT_BOT_MAX_AGE_S": 1800,
          "_nht_bot_proc": None, "_nht_bot_spawn_ts": 0.0,
          "_nht_bot_restarts": 0, "_nht_bot_spawn_failures": 0,
          "_nht_bot_last_error": "", "_nht_bot_rss_mb": 0.0,
          "_nht_bot_samples": 0}
    ns["_HYDRATE_DONE"].set()
    def _spawn():
        ns["_nht_bot_proc"] = _FakeProc()
        ns["_nht_bot_spawn_ts"] = time.time()
        ns["_nht_bot_restarts"] += 1
    def _kill_respawn(p):
        kills.append(p.pid)
        _spawn()
    ns["_nht_spawn_bot"] = _spawn
    ns["_nht_bot_kill_respawn"] = _kill_respawn
    exec(rss_fn.group(0), ns)
    exec(sup_fn.group(0), ns)
    t = threading.Thread(target=ns["_nht_bot_supervisor"], daemon=True)
    t.start()
    time.sleep(run_seconds)
    ns["_kills"] = kills
    if os.path.exists(hb):
        os.remove(hb)
    return ns

# T5: healthy bot (234.6MB) under the NEW 320 cap -> loop runs clean
ns5 = _run_supervisor(320.0, 234.6)
check("T5a loop iterated (samples >= 3)",
      ns5["_nht_bot_samples"] >= 3)
check("T5b last_error EMPTY (no UnboundLocalError)",
      ns5["_nht_bot_last_error"] == "")
check("T5c rss sampled from heartbeat",
      abs(ns5["_nht_bot_rss_mb"] - 234.6) < 0.01)
check("T5d NO kill under 320 cap", ns5["_kills"] == [])
check("T5e child spawned exactly once", ns5["_nht_bot_restarts"] == 1)

# T6: same healthy bot under the OLD 220 cap -> kill-loop (why 320)
ns6 = _run_supervisor(220.0, 234.6)
check("T6a old cap would kill the healthy bot", len(ns6["_kills"]) >= 1)

# T7: carried invariants
check("T7a worker mallopt kept", "mallopt(-8, 2)" in src)
check("T7b runner mallopt kept", "mallopt(-8, 2)" in runner)
check("T7c spawn defer kept", "_HYDRATE_DONE.wait(timeout=240)" in sup)
check("T7d status health-time refresh kept",
      "_nht_bot_rss_mb = round(float(_fresh), 1)" in src)
check("T7e samples field exposed", '"samples": _nht_bot_samples' in src)
spawner = re.search(r"def _nht_spawn_bot\(\):(.*?)(?=\ndef _|\Z)", src, re.S)
check("T7f spawner keeps local import sys",
      bool(spawner) and "import sys" in spawner.group(1))
check("T7g no preexec_fn anywhere", "preexec_fn" not in src.replace(
    "NEVER with preexec_fn", "").replace("preexec deathsig", "").replace(
    "via Popen(preexec_fn=...)", "").replace("hangs in\n    # preexec", ""))

print("=" * 40)
print(f"v34.14.22 suite: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
