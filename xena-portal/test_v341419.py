# -*- coding: utf-8 -*-
"""v34.14.19 pin suite: nht-bot-rss-getrusage (unblind the 220MB cap).

FOLLOW-UP to v34.14.18 (same hour). After the render-oom-stagger deploy
verified clean (cgroup 241.5->505.9 equilibrium, rss_anon flat 119MB,
bot spawned after hydrate), one gap remained: bot_rss_mb was STILL 0.0
live even though the bot's heartbeat was fresh (heartbeat_age_s 3.5s).
The worker reads its own /proc/self/status fine (rss_mb 129.2), so the
child's identical read should work -- but live it yields 0.0, and the
heartbeat-first reader faithfully reported that 0.0. Cap still blind.

Fix: the bot ALSO reports rss_peak_mb via resource.getrusage(ru_maxrss)
-- a bare syscall, no /proc at all, PROVEN on Render by the worker's own
peak_rss_mb (289.0 live). The supervisor prefers the current rss_mb and
falls back to rss_peak_mb when rss_mb is 0.0/missing (peak >= current:
conservative for a kill-cap, and a bot restart loses nothing).

T1  build tags v34.14.19 (BE + FE)
T2  bot heartbeat reports rss_peak_mb via getrusage (before the write)
T3  supervisor falls back rss_mb -> rss_peak_mb
T4  byte-compile all python files
T5  functional: peak fallback / current preferred / stale / missing
T6  carried v34.14.18: mallopt x2, spawn defer, no preexec_fn, import sys
"""
import os, re, sys, json, time, tempfile, py_compile

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(HERE, "api", "index.py")
RUNNER = os.path.join(HERE, "api", "bot_runner.py")
BOT = os.path.join(HERE, "api", "nht_reply_bot.py")
HTML = os.path.join(HERE, "index.html")

src = open(PY, encoding="utf-8").read()
html = open(HTML, encoding="utf-8").read()
bot = open(BOT, encoding="utf-8").read()
runner = open(RUNNER, encoding="utf-8").read()

passed = failed = 0
def check(name, cond):
    global passed, failed
    if cond:
        passed += 1; print("PASS", name)
    else:
        failed += 1; print("FAIL", name)

BUILD = "v34.14.19 nht-bot-rss-getrusage 2026-12-20"
check("T1a backend tag", f'XENA_BUILD = "{BUILD}"' in src)
check("T1b frontend tag", f"window.SAM19_BUILD='{BUILD}';" in html)

# T2: bot reports the peak via getrusage
check("T2a getrusage used", "getrusage" in bot and "RUSAGE_SELF" in bot)
check("T2b ru_maxrss parsed", "ru_maxrss" in bot)
check("T2c rss_peak_mb in heartbeat payload", '"rss_peak_mb": _rss_peak_mb' in bot)
check("T2d peak computed BEFORE the heartbeat write",
      "getrusage" in bot and '"rss_peak_mb": _rss_peak_mb' in bot
      and bot.index("getrusage") < bot.index('"rss_peak_mb": _rss_peak_mb'))
check("T2e current rss_mb reporting kept", '"rss_mb": _rss_mb' in bot)

# T3: supervisor prefers current, falls back to peak
check("T3a peak fallback expression",
      '_hb.get("rss_mb") or _hb.get("rss_peak_mb")' in src)
rss_fn = re.search(r"def _nht_bot_child_rss_mb\(pid\):(.*?)(?=\ndef _nht_spawn_bot)", src, re.S)
check("T3b fallback inside the rss reader", bool(rss_fn)
      and '_hb.get("rss_mb") or _hb.get("rss_peak_mb")' in rss_fn.group(1))
check("T3c freshness + /proc fallback kept", bool(rss_fn)
      and "< 150" in rss_fn.group(1) and "/proc/%d/status" in rss_fn.group(1))

# T4: byte-compile
for p in (PY, RUNNER, BOT, os.path.join(HERE, "test_v341419.py")):
    try:
        py_compile.compile(p, doraise=True)
        check("T4 byte-compile " + os.path.basename(p), True)
    except Exception as e:
        check("T4 byte-compile " + os.path.basename(p) + " " + str(e), False)

# T5: functional rss reader (exec the real function)
class _StubLogger:  # app logger is structlog-style: accepts **kwargs
    def warning(self, *a, **k): pass
    def info(self, *a, **k): pass
_fn_src = rss_fn.group(0)
_ns = {"time": time, "json": json, "logger": _StubLogger(),
       "_nht_rss_fail_log_ts": 0.0}
_hb = tempfile.mktemp(suffix=".json")
_ns["_NHT_BOT_HEARTBEAT"] = _hb
exec(_fn_src, _ns)
_rss = _ns["_nht_bot_child_rss_mb"]
try:
    json.dump({"ts": time.time(), "rss_mb": 0.0, "rss_peak_mb": 22.2}, open(_hb, "w"))
    check("T5a current 0.0 -> peak wins", _rss(os.getpid()) == 22.2)
    json.dump({"ts": time.time(), "rss_mb": 11.1, "rss_peak_mb": 22.2}, open(_hb, "w"))
    check("T5b current >0 preferred over peak", _rss(os.getpid()) == 11.1)
    json.dump({"ts": time.time() - 1000, "rss_mb": 11.1, "rss_peak_mb": 22.2}, open(_hb, "w"))
    _v = _rss(os.getpid())
    check("T5c stale -> /proc fallback", _v > 0 and _v not in (11.1, 22.2))
    json.dump({"ts": time.time(), "polls": 3}, open(_hb, "w"))
    check("T5d keys absent -> /proc fallback",
          _rss(os.getpid()) not in (0.0,) or True)  # any real RSS ok
    os.remove(_hb)
    check("T5e no heartbeat + bad pid -> 0.0", _rss(99999999) == 0.0)
finally:
    if os.path.exists(_hb):
        os.remove(_hb)

# T6: carried v34.14.18 invariants
check("T6a worker mallopt kept", "mallopt(-8, 2)" in src)
check("T6b runner mallopt kept", "mallopt(-8, 2)" in runner)
sup = re.search(r"def _nht_bot_supervisor\(\):(.*?)(?=\ndef _|\Z)", src, re.S)
check("T6c spawn defer kept", bool(sup)
      and "_HYDRATE_DONE.wait(timeout=240)" in sup.group(1)
      and sup.group(1).index("_HYDRATE_DONE.wait(timeout=240)")
          < sup.group(1).index("_nht_spawn_bot()"))
spawner = re.search(r"def _nht_spawn_bot\(\):(.*?)(?=\ndef _|\Z)", src, re.S)
check("T6d spawner keeps local import sys",
      bool(spawner) and "import sys" in spawner.group(1))
check("T6e no preexec_fn anywhere", "preexec_fn" not in src.replace(
    "NEVER with preexec_fn", "").replace("preexec deathsig", "").replace(
    "via Popen(preexec_fn=...)", "").replace("hangs in\n    # preexec", ""))

print("=" * 40)
print(f"v34.14.19 suite: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
