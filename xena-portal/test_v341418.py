# -*- coding: utf-8 -*-
"""v34.14.18 pin suite: render-oom-stagger (boot memory overlap).

USER REPORT (2026-12-20, 3 screenshots): Render Events showed a flap loop
"Instance failed: Ran out of memory (used over 512MB)" every minute after
the v34.14.17 deploy; chat showed "Server is restarting" / "HTTP 502".

Live diagnosis (fresh boots caught via /api/health): rss_anon 228.5 ->
312.0MB within ~30s of boot, then OOM. Cause: _start_boot_sync_machinery
starts the boot hydrate (transient ~300MB+ anon parsing the ~27MB / 23k
record snapshot) AND the NHT bot supervisor CONCURRENTLY, and the
supervisor spawned the ~100MB bot child instantly -> worker peak + child
+ page cache crosses the 512MB cgroup -> kill -> reboot -> repeat.

Fixes:
1. mallopt(M_ARENA_MAX=-8, 2) at import time in index.py (Render-only,
   placed AFTER the RUNNING_ON_RENDER definition) and in bot_runner.py --
   gthread arenas hoard freed memory; cap forces cross-thread reuse.
2. _nht_bot_supervisor defers the first spawn until _HYDRATE_DONE
   (bounded 240s) -- the hydrate peak and the child never coexist.
3. The bot reports its OWN VmRSS in the heartbeat file; the supervisor's
   _nht_bot_child_rss_mb reads the heartbeat first (fresh < 150s) and only
   falls back to /proc/<pid> (unreadable inside Render's sandbox, which
   is why bot_rss_mb was permanently 0.0 and the 220MB cap was blind).

T1  build tags v34.14.18 (BE + FE)
T2  index.py mallopt block: present, Render-gated, after RUNNING_ON_RENDER
T3  bot_runner.py mallopt present next to pdeathsig
T4  supervisor defers first spawn on _HYDRATE_DONE (bounded, ordered)
T5  _nht_bot_child_rss_mb: heartbeat-first, /proc fallback preserved
T6  bot heartbeat writes rss_mb read from /proc/self/status
T7  byte-compile all python files
T8  functional: mallopt(-8, 2) accepted by libc
T9  functional: heartbeat-first rss (fresh hit / stale fallback / 0.0)
T10 bot heartbeat keeps its previous keys (polls, last_event_ts)
T11 carried: spawner has local import sys; no preexec_fn anywhere
"""
import os, re, sys, json, time, logging, tempfile, py_compile, ctypes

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

BUILD = "v34.14.18 render-oom-stagger 2026-12-20"
check("T1a backend tag", f'XENA_BUILD = "{BUILD}"' in src)
check("T1b frontend tag", f"window.SAM19_BUILD='{BUILD}';" in html)

# T2: worker arena cap -- present, Render-gated, import-time placement
check("T2a mallopt(-8, 2) present", "mallopt(-8, 2)" in src)
check("T2b Render-gated block",
      "if RUNNING_ON_RENDER:\n    try:\n        import ctypes as _arena_ct" in src)
check("T2c placed AFTER RUNNING_ON_RENDER definition",
      "mallopt(-8, 2)" in src
      and src.index("mallopt(-8, 2)") > src.index("RUNNING_ON_RENDER = any("))
check("T2d runs at import time (before boot machinery def)",
      "mallopt(-8, 2)" in src
      and src.index("mallopt(-8, 2)") < src.index("def _start_boot_machinery"))
check("T2e success + failure logs",
      "malloc_arena_max_set" in src and "malloc_arena_max_failed" in src)

# T3: bot child arena cap
check("T3a runner mallopt present", "mallopt(-8, 2)" in runner)
check("T3b runner mallopt beside pdeathsig",
      "prctl(1, 9)" in runner
      and runner.index("prctl(1, 9)") < runner.index("mallopt(-8, 2)"))

# T4: supervisor spawn defer
sup = re.search(r"def _nht_bot_supervisor\(\):(.*?)(?=\ndef _|\Z)", src, re.S)
check("T4a supervisor found", bool(sup))
sup = sup.group(1) if sup else ""
check("T4b defer gate present",
      "RUNNING_ON_RENDER and not _HYDRATE_DONE.is_set()" in sup)
check("T4c bounded wait", "_HYDRATE_DONE.wait(timeout=240)" in sup)
check("T4d defer logged", "nht_bot_spawn_deferred" in sup)
check("T4e defer BEFORE first spawn",
      "_HYDRATE_DONE.wait(timeout=240)" in sup and "_nht_spawn_bot()" in sup
      and sup.index("_HYDRATE_DONE.wait(timeout=240)") < sup.index("_nht_spawn_bot()"))

# T5: heartbeat-first child RSS
rss_fn = re.search(r"def _nht_bot_child_rss_mb\(pid\):(.*?)(?=\ndef _nht_spawn_bot)", src, re.S)
check("T5a rss reader found", bool(rss_fn))
rss_fn = rss_fn.group(1) if rss_fn else ""
check("T5b reads heartbeat file", "_NHT_BOT_HEARTBEAT" in rss_fn)
check("T5c freshness bound 150s", "< 150" in rss_fn)
check("T5d heartbeat BEFORE /proc fallback",
      "_NHT_BOT_HEARTBEAT" in rss_fn and "/proc/%d/status" in rss_fn
      and rss_fn.index("_NHT_BOT_HEARTBEAT") < rss_fn.index("/proc/%d/status"))
check("T5e /proc fallback + throttled warn logs preserved",
      "nht_bot_rss_read_failed" in rss_fn and "nht_bot_rss_no_vmrss" in rss_fn)

# T6: bot self-reported RSS in heartbeat
check("T6a bot reads /proc/self/status", '"/proc/self/status"' in bot)
check("T6b VmRSS parsed", "VmRSS:" in bot)
check("T6c rss_mb in heartbeat payload", '"rss_mb": _rss_mb' in bot)
check("T6d rss read BEFORE the heartbeat write",
      '"/proc/self/status"' in bot and '"rss_mb": _rss_mb' in bot
      and bot.index('"/proc/self/status"') < bot.index('"rss_mb": _rss_mb'))

# T7: byte-compile
for p in (PY, RUNNER, BOT, os.path.join(HERE, "test_v341418.py")):
    try:
        py_compile.compile(p, doraise=True)
        check("T7 byte-compile " + os.path.basename(p), True)
    except Exception as e:
        check("T7 byte-compile " + os.path.basename(p) + " " + str(e), False)

# T8: functional mallopt -- accepted by glibc (skip-pass elsewhere)
try:
    _libc = ctypes.CDLL("libc.so.6")
    check("T8 mallopt(-8, 2) accepted by libc", _libc.mallopt(-8, 2) == 1)
except Exception as e:
    print("SKIP T8 mallopt functional (no glibc):", e)

# T9: functional heartbeat-first rss logic (exec the real function)
_fn_src = re.search(r"def _nht_bot_child_rss_mb\(pid\):(.*?)(?=\ndef _nht_spawn_bot)",
                    src, re.S).group(0)
class _StubLogger:  # app logger is structlog-style: accepts **kwargs
    def warning(self, *a, **k): pass
    def info(self, *a, **k): pass
_ns = {"time": time, "json": json, "logger": _StubLogger(),
       "_nht_rss_fail_log_ts": 0.0}
_hb_path = tempfile.mktemp(suffix=".json")
_ns["_NHT_BOT_HEARTBEAT"] = _hb_path
exec(_fn_src, _ns)
_rss = _ns["_nht_bot_child_rss_mb"]
try:
    json.dump({"ts": time.time(), "rss_mb": 123.4}, open(_hb_path, "w"))
    check("T9a fresh heartbeat wins", _rss(os.getpid()) == 123.4)
    json.dump({"ts": time.time() - 1000, "rss_mb": 123.4}, open(_hb_path, "w"))
    _v = _rss(os.getpid())
    check("T9b stale heartbeat -> /proc fallback", _v > 0 and _v != 123.4)
    os.remove(_hb_path)
    check("T9c no heartbeat + bad pid -> 0.0", _rss(99999999) == 0.0)
finally:
    if os.path.exists(_hb_path):
        os.remove(_hb_path)

# T10: previous heartbeat keys preserved
check("T10a polls key kept", '"polls": _polls' in bot)
check("T10b last_event_ts key kept", '"last_event_ts": self._last_event_ts' in bot)

# T11: carried invariants
spawner = re.search(r"def _nht_spawn_bot\(\):(.*?)(?=\ndef _|\Z)", src, re.S)
check("T11a spawner keeps local import sys",
      bool(spawner) and "import sys" in spawner.group(1))
check("T11b no preexec_fn anywhere", "preexec_fn" not in src.replace(
    "NEVER with preexec_fn", "").replace("preexec deathsig", "").replace(
    "via Popen(preexec_fn=...)", "").replace("hangs in\n    # preexec", ""))

print("=" * 40)
print(f"v34.14.18 suite: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
