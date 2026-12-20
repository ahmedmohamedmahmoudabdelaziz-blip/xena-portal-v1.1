# -*- coding: utf-8 -*-
"""v34.14.20 pin suite: nht-bot-rss-probe (diagnostic, zero behaviour change).

v34.14.19 verified the OOM fix (anon flat ~120MB, no flap) but bot_rss_mb
was STILL 0.0 live with a fresh heartbeat -- and the worker's own
/proc/self/status + getrusage reads both WORK live, so "the sandbox blocks
them" does not explain the child yielding 0.0. Two remaining hypotheses:
  A) the bot child's own RSS reads fail/zero on Render (heartbeat file
     genuinely has rss_mb 0.0 AND rss_peak_mb 0.0);
  B) the file is fine and the supervisor's read path is broken.
_nht_bot_status already json.loads the whole heartbeat at every health
poll -- it now surfaces rss_mb / rss_peak_mb verbatim as hb_rss_mb /
hb_rss_peak_mb, which decides A vs B at the next /api/health.

T1  build tags v34.14.20 (BE + FE)
T2  _nht_bot_status surfaces hb_rss_mb + hb_rss_peak_mb (static)
T3  functional: status echoes the heartbeat's rss keys verbatim
T4  byte-compile all python files
T5  carried v34.14.18/19: getrusage in bot, fallback expr, mallopt x2,
    spawn defer, no preexec_fn, local import sys in spawner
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

BUILD = "v34.14.20 nht-bot-rss-probe 2026-12-20"
check("T1a backend tag", f'XENA_BUILD = "{BUILD}"' in src)
check("T1b frontend tag", f"window.SAM19_BUILD='{BUILD}';" in html)

# T2: status surfaces the heartbeat's rss keys
st = re.search(r"def _nht_bot_status\(\):(.*?)(?=\ndef _|\Z)", src, re.S)
check("T2a status found", bool(st))
st = st.group(1) if st else ""
check("T2b reads rss_mb from heartbeat", '_hbd.get("rss_mb")' in st)
check("T2c reads rss_peak_mb from heartbeat", '_hbd.get("rss_peak_mb")' in st)
check("T2d returns both probe fields",
      '"hb_rss_mb": _hb_rss' in st and '"hb_rss_peak_mb": _hb_peak' in st)
check("T2e last_event_ts read kept", '"last_event_ts"' in st)

# T3: functional status probe (exec the real function)
_fn_src = re.search(r"def _nht_bot_status\(\):(.*?)(?=\ndef _|\Z)", src, re.S).group(0)
_hb = tempfile.mktemp(suffix=".json")
json.dump({"ts": time.time(), "pid": 61, "polls": 3,
           "rss_mb": 11.1, "rss_peak_mb": 22.2,
           "last_event_ts": None}, open(_hb, "w"))
_ns = {"os": os, "time": time, "json": json,
       "_nht_bot_proc": None, "_nht_bot_spawn_ts": 0.0,
       "_nht_bot_restarts": 1, "_nht_bot_spawn_failures": 0,
       "_nht_bot_last_error": "", "_nht_bot_rss_mb": 0.0,
       "_NHT_BOT_MAX_MB": 220, "_NHT_BOT_MAX_AGE_S": 1800,
       "_NHT_BOT_HEARTBEAT": _hb}
exec(_fn_src, _ns)
try:
    _out = _ns["_nht_bot_status"]()
    check("T3a hb_rss_mb echoed", _out.get("hb_rss_mb") == 11.1)
    check("T3b hb_rss_peak_mb echoed", _out.get("hb_rss_peak_mb") == 22.2)
    check("T3c heartbeat age computed",
          _out.get("heartbeat_age_s") is not None
          and _out.get("heartbeat_age_s") < 60)
    check("T3d supervisor global still reported", _out.get("bot_rss_mb") == 0.0)
finally:
    if os.path.exists(_hb):
        os.remove(_hb)

# T4: byte-compile
for p in (PY, RUNNER, BOT, os.path.join(HERE, "test_v341420.py")):
    try:
        py_compile.compile(p, doraise=True)
        check("T4 byte-compile " + os.path.basename(p), True)
    except Exception as e:
        check("T4 byte-compile " + os.path.basename(p) + " " + str(e), False)

# T5: carried invariants
check("T5a bot getrusage kept", "getrusage" in bot and '"rss_peak_mb": _rss_peak_mb' in bot)
check("T5b supervisor peak fallback kept",
      '_hb.get("rss_mb") or _hb.get("rss_peak_mb")' in src)
check("T5c worker mallopt kept", "mallopt(-8, 2)" in src)
check("T5d runner mallopt kept", "mallopt(-8, 2)" in runner)
sup = re.search(r"def _nht_bot_supervisor\(\):(.*?)(?=\ndef _|\Z)", src, re.S)
check("T5e spawn defer kept", bool(sup)
      and "_HYDRATE_DONE.wait(timeout=240)" in sup.group(1))
spawner = re.search(r"def _nht_spawn_bot\(\):(.*?)(?=\ndef _|\Z)", src, re.S)
check("T5f spawner keeps local import sys",
      bool(spawner) and "import sys" in spawner.group(1))
check("T5g no preexec_fn anywhere", "preexec_fn" not in src.replace(
    "NEVER with preexec_fn", "").replace("preexec deathsig", "").replace(
    "via Popen(preexec_fn=...)", "").replace("hangs in\n    # preexec", ""))

print("=" * 40)
print(f"v34.14.20 suite: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
