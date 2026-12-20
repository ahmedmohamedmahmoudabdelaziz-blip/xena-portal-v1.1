# -*- coding: utf-8 -*-
"""v34.14.21 pin suite: nht-bot-loop-probe (surface the loop's failure).

v34.14.20's probe was DECISIVE: live health showed hb_rss_mb 234.6 /
hb_rss_peak_mb 289.0 (the heartbeat file is GOOD; the bot child's own
reads work fine) while bot_rss_mb stayed 0.0. So the supervisor LOOP
either is not iterating or is raising every cycle and having it
swallowed by its bare `except Exception: pass`.

Changes:
1. The loop's bare except now records the exception into
   _nht_bot_last_error (surfaced live via /api/health nht.last_error).
2. _nht_bot_samples counts loop iterations, surfaced as nht.samples.
3. _nht_bot_status refreshes _nht_bot_rss_mb from a fresh heartbeat at
   health time, so the reported value is correct while the loop's own
   sampling is under investigation.

T1  build tags v34.14.21 (BE + FE)
T2  loop error recorded, not swallowed; samples incremented in-loop
T3  status: global decl, health-time refresh, samples field
T4  byte-compile all python files
T5  functional: status refreshes the global from a fresh heartbeat
T6  carried: probe fields, getrusage, fallback expr, mallopt x2,
    spawn defer, no preexec_fn, local import sys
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

BUILD = "v34.14.21 nht-bot-loop-probe 2026-12-20"
check("T1a backend tag", f'XENA_BUILD = "{BUILD}"' in src)
check("T1b frontend tag", f"window.SAM19_BUILD='{BUILD}';" in html)

# T2: supervisor loop instrumentation
sup = re.search(r"def _nht_bot_supervisor\(\):(.*?)(?=\ndef _|\Z)", src, re.S)
check("T2a supervisor found", bool(sup))
sup = sup.group(1) if sup else ""
check("T2b loop error recorded to last_error",
      '_nht_bot_last_error = "loop: %s" % str(_loop_e)[:150]' in sup)
check("T2c no bare swallow left", "except Exception:\n            pass" not in sup)
check("T2d samples incremented in loop", "_nht_bot_samples += 1" in sup)
check("T2e globals declared",
      "global _nht_bot_rss_mb, _nht_bot_samples, _nht_bot_last_error" in sup)
check("T2f module global initialised", "_nht_bot_samples = 0" in src)

# T3: status changes
st = re.search(r"def _nht_bot_status\(\):(.*?)(?=\ndef _|\Z)", src, re.S)
check("T3a status found", bool(st))
st = st.group(1) if st else ""
check("T3b global declaration present", "global _nht_bot_rss_mb" in st)
check("T3c health-time refresh",
      '_fresh = _hbd.get("rss_mb") or _hbd.get("rss_peak_mb")' in st
      and "_nht_bot_rss_mb = round(float(_fresh), 1)" in st)
check("T3d samples field exposed", '"samples": _nht_bot_samples' in st)
check("T3e probe fields kept",
      '"hb_rss_mb": _hb_rss' in st and '"hb_rss_peak_mb": _hb_peak' in st)

# T4: byte-compile
for p in (PY, RUNNER, BOT, os.path.join(HERE, "test_v341421.py")):
    try:
        py_compile.compile(p, doraise=True)
        check("T4 byte-compile " + os.path.basename(p), True)
    except Exception as e:
        check("T4 byte-compile " + os.path.basename(p) + " " + str(e), False)

# T5: functional health-time refresh (exec the real status function)
_fn_src = re.search(r"def _nht_bot_status\(\):(.*?)(?=\ndef _|\Z)", src, re.S).group(0)
_hb = tempfile.mktemp(suffix=".json")
json.dump({"ts": time.time(), "pid": 60, "polls": 3,
           "rss_mb": 234.6, "rss_peak_mb": 289.0,
           "last_event_ts": None}, open(_hb, "w"))
_ns = {"os": os, "time": time, "json": json,
       "_nht_bot_proc": None, "_nht_bot_spawn_ts": 0.0,
       "_nht_bot_restarts": 1, "_nht_bot_spawn_failures": 0,
       "_nht_bot_last_error": "", "_nht_bot_rss_mb": 0.0,
       "_nht_bot_samples": 0,
       "_NHT_BOT_MAX_MB": 220, "_NHT_BOT_MAX_AGE_S": 1800,
       "_NHT_BOT_HEARTBEAT": _hb}
exec(_fn_src, _ns)
try:
    _out = _ns["_nht_bot_status"]()
    check("T5a global refreshed from fresh heartbeat",
          _ns["_nht_bot_rss_mb"] == 234.6 and _out["bot_rss_mb"] == 234.6)
    check("T5b probe fields still verbatim",
          _out["hb_rss_mb"] == 234.6 and _out["hb_rss_peak_mb"] == 289.0)
    # stale heartbeat -> no refresh
    json.dump({"ts": time.time() - 1000, "rss_mb": 99.9,
               "rss_peak_mb": 99.9}, open(_hb, "w"))
    os.utime(_hb, (time.time() - 1000, time.time() - 1000))
    _ns["_nht_bot_rss_mb"] = 0.0
    _out2 = _ns["_nht_bot_status"]()
    check("T5c stale heartbeat -> no refresh", _out2["bot_rss_mb"] == 0.0)
finally:
    if os.path.exists(_hb):
        os.remove(_hb)

# T6: carried invariants
check("T6a bot getrusage kept", "getrusage" in bot and '"rss_peak_mb": _rss_peak_mb' in bot)
check("T6b supervisor peak fallback kept",
      '_hb.get("rss_mb") or _hb.get("rss_peak_mb")' in src)
check("T6c worker mallopt kept", "mallopt(-8, 2)" in src)
check("T6d runner mallopt kept", "mallopt(-8, 2)" in runner)
check("T6e spawn defer kept", "_HYDRATE_DONE.wait(timeout=240)" in sup)
spawner = re.search(r"def _nht_spawn_bot\(\):(.*?)(?=\ndef _|\Z)", src, re.S)
check("T6f spawner keeps local import sys",
      bool(spawner) and "import sys" in spawner.group(1))
check("T6g no preexec_fn anywhere", "preexec_fn" not in src.replace(
    "NEVER with preexec_fn", "").replace("preexec deathsig", "").replace(
    "via Popen(preexec_fn=...)", "").replace("hangs in\n    # preexec", ""))

print("=" * 40)
print(f"v34.14.21 suite: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
